"""O protocolo A2A visto pela plataforma: pedir a outro agente (enviar) e servir um dos nossos (app_a2a).

Um pedido acaba de uma destas maneiras (o estado da tarefa A2A):
- concluído: a resposta;
- à espera de resposta (INPUT_REQUIRED): o agente fez uma pergunta e precisa da resposta para continuar. A mensagem
  seguinte leva o id da tarefa. Um agente nosso diz que é este o caso com a ferramenta pedir_informacao;
- falhado, recusado, cancelado ou à espera de uma autorização (AUTH_REQUIRED): uma falha, nunca uma resposta vazia.

Quem desiste de esperar (FLEET_A2A_TIMEOUT) cancela a tarefa, e o agente chamado cancela as que por sua vez pediu.
O que uma ferramenta já tinha começado a fazer nesse momento pode chegar ao fim.

Os dados que a plataforma junta a um pedido são uma extensão A2A que o cartão declara (docs/extensao-a2a.md). Só
seguem para agentes que a declaram: um agente de fora não recebe, por exemplo, o email de quem pede.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, NamedTuple

import httpx
from a2a.client import ClientConfig, create_client
from a2a.client.card_resolver import parse_agent_card
from a2a.helpers.proto_helpers import get_message_text, get_stream_response_text, new_text_message
from a2a.types import CancelTaskRequest, Message, Role, SendMessageRequest, StreamResponse, Task, TaskState
from a2a.utils.errors import TaskNotFoundError, UnsupportedOperationError
from google.adk.a2a.executor.a2a_agent_executor import A2aAgentExecutor
from google.adk.a2a.executor.config import A2aAgentExecutorConfig, ExecuteInterceptor
from google.adk.a2a.utils.agent_to_a2a import to_a2a
from google.adk.tools import ToolContext
from google.protobuf.json_format import MessageToDict
from google.protobuf.struct_pb2 import Struct

from . import chave
from .process import EXTENSAO, PASSO_KEY, SIMULAR_KEY, metadado

logger = logging.getLogger(__name__)

CALL_TIMEOUT = float(os.environ.get("FLEET_A2A_TIMEOUT", "120"))
CANCEL_TIMEOUT = 10.0
# No estado da sessão: o pedido atual acaba com uma pergunta à pessoa, e não com a resposta.
PERGUNTA_KEY = "fleet_pergunta"
# Também no estado da sessão: o que segue com a resposta deste pedido, nos metadados A2A.
EXTRA_KEY = "fleet_extra"

_MAL = {
    TaskState.TASK_STATE_FAILED: "the agent could not finish the request",
    TaskState.TASK_STATE_REJECTED: "the agent refused the request",
    TaskState.TASK_STATE_CANCELED: "the request was cancelled before the agent finished",
    TaskState.TASK_STATE_AUTH_REQUIRED: "the agent needs an authorisation that the platform can't give",
}
_FIM = {*_MAL, TaskState.TASK_STATE_COMPLETED, TaskState.TASK_STATE_INPUT_REQUIRED}


class Resposta(NamedTuple):
    texto: str
    context_id: str | None = None
    # A tarefa que ficou à espera, se o texto é uma pergunta: a mensagem seguinte ao mesmo agente leva-a.
    pergunta: str = ""
    # O que o agente juntou à resposta para quem o chamou (EXTRA_KEY), ex.: que áreas responderam. A pessoa não o vê.
    extra: dict[str, Any] = {}


class Desistiu(RuntimeError):
    """O agente não respondeu a tempo. A conversa com ele ficou a meio: a próxima começa de novo."""


# --- pedir a outro agente -----------------------------------------------------------
def pedido_a2a(message: str, meta: dict[str, Any], context_id: str | None = None, task_id: str | None = None) -> SendMessageRequest:
    """Mensagem A2A com os dados da plataforma (quem chama, process id) no pedido."""
    msg = new_text_message(message, role=Role.ROLE_USER, context_id=context_id or None, task_id=task_id or None)
    metadata = Struct()
    metadata.update(meta)
    return SendMessageRequest(message=msg, metadata=metadata)


def _com_extensao(card_json: dict[str, Any], request: SendMessageRequest) -> tuple[SendMessageRequest, dict[str, str]]:
    """O pedido como segue para este agente, e os cabeçalhos: com os dados da plataforma só se ele os declara."""
    out = SendMessageRequest()
    out.CopyFrom(request)
    out.ClearField("metadata")
    declaradas = {e.get("uri") for e in (card_json.get("capabilities") or {}).get("extensions") or []}
    if EXTENSAO not in declaradas:
        if SIMULAR_KEY in request.metadata.fields:
            raise RuntimeError("this is a test, and an agent from outside the platform can't simulate: it would do it for real")
        return out, {}
    if not request.metadata.fields:
        return out, {}
    out.metadata.fields[EXTENSAO].struct_value.CopyFrom(request.metadata)
    out.message.extensions.append(EXTENSAO)
    return out, {"A2A-Extensions": EXTENSAO}


def _juntar(tarefa: Task, r: StreamResponse) -> Task:
    """O estado da tarefa depois de mais um acontecimento."""
    if r.HasField("task"):
        return r.task
    if r.HasField("status_update"):
        u = r.status_update
        tarefa.id, tarefa.context_id = u.task_id or tarefa.id, u.context_id or tarefa.context_id
        tarefa.status.CopyFrom(u.status)
        tarefa.metadata.MergeFrom(u.metadata)
    elif r.HasField("artifact_update"):
        novo = r.artifact_update.artifact
        velho = next((a for a in tarefa.artifacts if a.artifact_id == novo.artifact_id), None)
        if velho is None:
            tarefa.artifacts.append(novo)
        elif r.artifact_update.append:
            velho.parts.extend(novo.parts)
        else:
            velho.CopyFrom(novo)
    return tarefa


async def _cancelar(client: Any, task_id: str) -> bool:
    try:
        async with asyncio.timeout(CANCEL_TIMEOUT):
            await client.cancel_task(CancelTaskRequest(id=task_id))
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not cancel task %s: %s", task_id, e)
        return False


async def _pedir(client: Any, request: SendMessageRequest, espera: float) -> Task | Message:
    """Envia e espera até ao fim. Se não chegar ao fim, por qualquer razão, cancela a tarefa."""
    tarefa = Task()
    acabou = False
    try:
        async with asyncio.timeout(espera):
            async for r in client.send_message(request):
                if r.HasField("message"):
                    acabou = True
                    return r.message
                tarefa = _juntar(tarefa, r)
                if tarefa.status.state in _FIM:
                    acabou = True
                    return tarefa
        raise RuntimeError("the agent stopped answering before it finished")
    except TimeoutError as e:
        # shield: quem nos chamou pode cancelar-nos enquanto cancelamos.
        cancelada = bool(tarefa.id) and await asyncio.shield(_cancelar(client, tarefa.id))
        acabou = True
        raise Desistiu(f"no answer in {espera:g} seconds; " + (
            "the request was cancelled" if cancelada else "it couldn't be cancelled, so the agent may still finish it")) from e
    finally:
        if tarefa.id and not acabou:
            await asyncio.shield(_cancelar(client, tarefa.id))


async def enviar(card_json: dict[str, Any], request: SendMessageRequest, espera: float | None = None) -> Resposta:
    """Envia um pedido A2A ao agente do cartão e espera pela resposta.

    Um pedido que o agente não conseguiu acabar, recusou ou cancelou é uma falha, não uma resposta.
    """
    espera = espera or CALL_TIMEOUT
    request, extensao = _com_extensao(card_json, request)
    # O agente chamado pode demorar (modelo + ferramentas): os 5 s por omissão
    # do httpx não chegam. FLEET_A2A_TIMEOUT (omissão 120 s).
    http = httpx.AsyncClient(timeout=httpx.Timeout(espera + CANCEL_TIMEOUT, connect=10.0),
                             headers={**chave.cabecalhos_para(card_json), **extensao})
    # Por partes (streaming), se o agente o fizer: o id da tarefa chega logo, e sem ele não se pode cancelar.
    client = await create_client(parse_agent_card(card_json), client_config=ClientConfig(streaming=True, httpx_client=http))
    async with http, client:
        try:
            fim = await _pedir(client, request, espera)
        except (TaskNotFoundError, UnsupportedOperationError):
            if not request.message.task_id:
                raise
            # A tarefa que esperava pela resposta já não existe (o agente reiniciou): começa outra na mesma conversa.
            request.message.ClearField("task_id")
            fim = await _pedir(client, request, espera)
    if isinstance(fim, Message):
        return Resposta(get_message_text(fim), fim.context_id or None)
    texto = get_stream_response_text(StreamResponse(task=fim))
    if fim.status.state in _MAL:
        motivo = get_message_text(fim.status.message) or texto
        raise RuntimeError(_MAL[fim.status.state] + (f": {motivo}" if motivo else ""))
    # A resposta deve vir nos artefactos, mas há agentes que a põem só na mensagem do estado.
    texto = texto or get_message_text(fim.status.message)
    a_espera = fim.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
    extra = MessageToDict(fim.metadata).get(EXTRA_KEY) if fim.HasField("metadata") else None
    return Resposta(texto, fim.context_id or None, fim.id if a_espera else "", extra if isinstance(extra, dict) else {})


# --- servir um agente nosso ---------------------------------------------------------
# Regra da plataforma, para todos os agentes que têm pedir_informacao: sem ela, o modelo escreve muitas vezes a
# pergunta como texto normal, e o pedido acaba como concluído.
PERGUNTA_INSTRUCAO = """
WHEN YOUR REPLY ASKS THE PERSON FOR SOMETHING. This wins over your other instructions:
- Before you write a reply, check: does it ask the person for something, or say that you need to know something from
  them, to answer or finish this request? If so, don't write it as text: call pedir_informacao with the whole reply,
  including everything you can already answer.
- It doesn't have to be a question mark: "to tell you how many days you have, I need to know the child's age" asks too.
- Ask only for what changes the answer and neither the request nor your tools give. If you can answer in full for every
  case, do that and ask nothing.
- A condition is not a question. When all that is missing is whether the person meets one (they told the company in
  time, they have the proof), state the condition and finish: don't ask if they meet it.
- Say first everything you can already answer, such as the rule or the limits for each case, and only then ask.
- When what the person asked for is itself made of questions or items to fill in (a checklist, a form, a questionnaire, a message to send
  to someone), that text is your finished answer, not a question of yours: write it as usual.
- An offer of more help, or telling the person to contact someone, is not a question: write that reply as usual.
- If pedir_informacao gives an error, do what the error says.
"""


# Junta-se às instruções quando o pedido anterior da conversa acabou numa pergunta.
RESPONDEU_INSTRUCAO = """
Your last reply in this conversation asked the person for something, and this message may be their answer. If it is,
finish now with what they told you. Don't ask whether they meet a condition, and don't ask again for anything you
already asked: say what applies in each case. Ask another question only if you can't say anything useful without it, or if your instructions want a
confirmation before you do something.
"""


def pedir_informacao(resposta: str, tool_context: ToolContext) -> dict[str, Any]:
    """Ends your turn with a question to the person, when you can't finish without something only they can tell you.

    Look for it first with your other tools: use this only for what you can't find. Don't use it to offer more help.

    Args:
        resposta: your whole reply, in the person's language: what you can already answer, if anything, and then the
            question. The person gets it word for word.

    Returns:
        status. After ok there is nothing left to do: the person's answer comes in the next message.
    """
    if metadado(getattr(tool_context, "run_config", None), PASSO_KEY):
        return {"status": "error", "error": "This is a step of a process: say what is missing in the RESULT line, as the request asks."}
    if not resposta.strip():
        return {"status": "error", "error": "Write the question."}
    tool_context.state[f"temp:{PERGUNTA_KEY}:{tool_context.invocation_id}"] = resposta.strip()
    marcar_pergunta(tool_context)
    return {"status": "ok"}


def marcar_pergunta(contexto: Any) -> None:
    contexto.state[PERGUNTA_KEY] = True


def respondeu(contexto: Any) -> bool:
    """O pedido anterior desta conversa acabou numa pergunta."""
    return bool(contexto.state.get(f"temp:{PERGUNTA_KEY}_anterior:{contexto.invocation_id}"))


def comecar_pedido(contexto: Any) -> None:
    """No início de cada pedido: guarda se o anterior acabou numa pergunta, e este começa sem nenhuma."""
    contexto.state[f"temp:{PERGUNTA_KEY}_anterior:{contexto.invocation_id}"] = bool(contexto.state.get(PERGUNTA_KEY))
    contexto.state[PERGUNTA_KEY] = False
    contexto.state[EXTRA_KEY] = {}


def juntar_extra(contexto: Any, **dados: Any) -> None:
    contexto.state[EXTRA_KEY] = {**dict(contexto.state.get(EXTRA_KEY) or {}), **dados}


def pergunta_a_entregar(contexto: Any) -> str:
    """O texto que pedir_informacao deixou pronto neste pedido, ou ""."""
    return str(contexto.state.get(f"temp:{PERGUNTA_KEY}:{contexto.invocation_id}") or "")


async def _continuar(context: Any) -> Any:
    """A pessoa respondeu à pergunta em texto. O ADK só esperava a resposta de uma função, e recusava-a."""
    tarefa = context.current_task
    if tarefa and tarefa.status.state == TaskState.TASK_STATE_INPUT_REQUIRED:
        tarefa.status.state = TaskState.TASK_STATE_WORKING
    return context


async def _estado_final(contexto: Any, evento: Any) -> Any:
    """Uma pergunta deixa a tarefa à espera de resposta, em vez de concluída."""
    if evento.status.state == TaskState.TASK_STATE_COMPLETED:
        sessao = await contexto.runner.session_service.get_session(
            app_name=contexto.app_name, user_id=contexto.user_id, session_id=contexto.session_id)
        if sessao and sessao.state.get(PERGUNTA_KEY):
            evento.status.state = TaskState.TASK_STATE_INPUT_REQUIRED
        if sessao and (extra := sessao.state.get(EXTRA_KEY)):
            evento.metadata.update({EXTRA_KEY: extra})
    return evento


def app_a2a(agent: Any, card: Any, lifespan: Any = None) -> Any:
    """App ASGI que serve um agente ADK por A2A."""
    config = A2aAgentExecutorConfig(execute_interceptors=[ExecuteInterceptor(before_agent=_continuar, after_agent=_estado_final)])
    return to_a2a(agent, agent_card=card, lifespan=lifespan,
                  agent_executor_factory=lambda runner: A2aAgentExecutor(runner=runner, config=config))
