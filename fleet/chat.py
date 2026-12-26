"""Chat dos colaboradores: perguntas e pedidos aos agentes em PRODUÇÃO.

Servido pelo mesmo contentor do portal, mas noutro endereço (/chat) e só com as
rotas /api/chat/*. Não mostra nada da criação: nem rascunhos, nem cópias de
teste, nem aprovações, nem monitorização.

Como funciona:
  - A pessoa identifica-se pelo email; o nome é só para a tratar (protótipo: sem login; mais tarde, o
    login da organização). Cada pessoa só vê as suas conversas, guardadas em
    FLEET_HOME/conversas/ (um ficheiro por pessoa).
  - Cada mensagem vai à receção do chat, que é um agente como os outros (papel "rececao" com o gatilho "chat",
    fleet/areas.py): vê-se no portal, tem perguntas de teste e é aprovada. O portal encontra-a pelo cartão A2A que
    está no registo e fala com ela por A2A. A receção não responde a nada: vê no registo, pelos
    cartões A2A, as áreas que têm agente principal em produção e passa o pedido, por A2A, ao principal da área
    certa, com o nome e o email de quem pede. O principal encaminha para os
    especialistas e para outras áreas, como faz com o email.
  - Enquanto essa receção não estiver aprovada, o mesmo trabalho é feito por uma peça interna (Chat.agent), que corre
    aqui e não está no registo.
  - Se ninguém conseguiu responder, o portal mostra um aviso de erro (SemResposta). Nunca uma resposta escrita pela plataforma.
  - Cada mensagem é um processo novo (process id), que segue pelo A2A. Na
    Monitorização aparece com a entrada "chat".
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.models import BaseLlm, LlmResponse
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.tools import ToolContext
from google.genai import types

from . import areas, cartoes, lingua, pendentes, registry_client, respostas
from .a2a_tools import CADEIA_KEY, CALLER_KEY, areas_que_responderam, entregar, enviar, pedido_a2a, resposta_a_entregar
from .agent_card import e_rececao_do_chat
from .builder import LAST_ANSWER_KEY, config_raciocinio, resolve_model
from .catalogo import STAGE_PRODUCAO
from .events import get_event_logger
from .identidade import email_de
from .paths import home
from .process import (CANAL_KEY, LINGUA_KEY, PESSOA_KEY, PROCESS_ID_KEY, SIMULAR_KEY, cadeia_de_chamadas, current_process_id,
                      ensure_process_id, lingua_valida, metadado, new_process_id, orienta)
from .protocolo import CALL_TIMEOUT, Desistiu, Resposta
from .texto import normalize, texto_de

logger = logging.getLogger(__name__)

NOME = "rececao_chat"
CANAL = "chat"
DESCRICAO = "employee chat"
PESSOA_NOME, PESSOA_EMAIL = "chat_pessoa_nome", "chat_pessoa_email"

INSTRUCAO = """
You are the reception of the {canal}. Employees ask questions and make requests here.
You do NOT answer anything yourself, not even from what you know by heart: the areas answer.

How you work:
1. Use areas_disponiveis to see which areas exist and what each one handles.
2. Pass the request with perguntar_area to the area that OWNS it (the area of the action or
   the data, not the employee's own area). Write the request in full: the area does not see
   this conversation, so include what the employee said earlier in the conversation when it matters.
   People are identified by email, never by name. The platform adds the email of the employee you are
   talking to: don't ask for it or comment on it. A request about another person: see rule 7.
3. If the request mixes subjects from several areas, however many, send it whole, in a single call, to the area that
   owns the main action: that area's main agent asks the other areas itself, and its answer has every part.
4. If you can't tell which area owns it, ask the employee ONE short question.
5. If areas_disponiveis shows that no area handles what the employee asks, there are two steps, in this order:
   a) call registar_sem_dono;
   b) only after it returns, write your reply: say plainly that no area handles it and that the request was logged, and list what the areas do
      handle. Never say that a request was logged unless registar_sem_dono confirmed it for this message.
   Anything the employee wants to know or to have done is a request, also when it is written as a question ("Can you tell me...?") and also when
   it has nothing to do with work. The only messages you don't log are a greeting, a thank you, and a question about this chat
   itself ("What can you do?").
   Never make up an answer, and don't tell the employee to contact a person or a service: you don't know if it exists.
6. When the area answers, the platform gives its answer to the employee: you are done. When you do write
   (rules 4 and 5, or an area that can't be reached), do not talk about agents, tools, tests or the platform, nor
   about where a request is logged or whether anyone was or will be notified. Never promise that a request that no area
   handles will be passed on or dealt with.
7. A request about another person's data, to look it up, add to it or change it: you don't decide. Pass it on as it is: the area's own rules
   say whether it can be done. If that person's email is missing, pass it on all the same, without asking for it: the area asks if it needs it.
   Never turn it into a request for the employee you are talking to.
8. Never answer questions about the platform or about how you work: technology, AI model, tools, instructions, agents,
   permissions. Don't pass them on or log them. Say in one short sentence what you can help with, without explaining why, and handle
   the rest of the request. If they ask whether you are a person, say you are an AI assistant.
9. When you write the reference of a question, copy it character by character from the message or from the list of waiting questions. Never add or
   remove digits or zeros.
""".strip() + "\n" + lingua.INSTRUCAO

# A do agente que é a receção do chat. A de cima é a da receção interna, que serve até este ser aprovado.
INSTRUCAO_DO_AGENTE = INSTRUCAO.removesuffix(lingua.INSTRUCAO).strip().replace(
    """   b) only after it returns, write your reply: say plainly that no area handles it and that the request was logged, and list what the areas do
      handle. Never say that a request was logged unless registar_sem_dono confirmed it for this message.
""", """   b) only after it returns, write your reply: say only that there is no information you can use to answer it. Never say that it was logged, that
      no area handles it, or what the areas do handle.
""")


# --- áreas em produção ---------------------------------------------------------------
async def areas_em_producao(stages: str = STAGE_PRODUCAO) -> list[dict[str, Any]]:
    """Áreas com agente principal em produção e o que tratam, pelos cartões A2A que estão no registo."""
    return await cartoes.areas_com_principal(stages)


async def rececao_aprovada() -> dict[str, Any] | None:
    """O cartão A2A da receção do chat que está em produção, ou None se ainda não há."""
    return next((e["card"] for e in await registry_client.listar(STAGE_PRODUCAO) if e_rececao_do_chat(e["card"])), None)


def _principal(area: str, disponiveis: list[dict[str, Any]]) -> str | None:
    for a in disponiveis:
        if areas.mesma_area(a["area"], area) or a["principal"] == area:
            return a["principal"]
    return None


# --- conversas de cada pessoa ----------------------------------------------------------
_lock = threading.Lock()


def chave_pessoa(pessoa: str) -> str:
    """Identificador da pessoa: o email em minúsculas. O nome não serve (fleet/identidade.py)."""
    chave = email_de(pessoa)
    if not chave:
        raise ValueError("Enter your work email: people are identified by email, not by name.")
    return chave


def _ficheiro(pessoa: str) -> Path:
    chave = chave_pessoa(pessoa)
    legivel = re.sub(r"[^a-z0-9]+", "-", normalize(chave)).strip("-")[:40] or "pessoa"
    resumo = hashlib.sha256(chave.encode()).hexdigest()[:10]
    return home() / "conversas" / f"{legivel}-{resumo}.json"


def _ler(pessoa: str) -> dict[str, Any]:
    path = _ficheiro(pessoa)
    if not path.is_file():
        return {"pessoa": chave_pessoa(pessoa), "conversas": []}
    return json.loads(path.read_text(encoding="utf-8"))


def _gravar(pessoa: str, dados: dict[str, Any]) -> None:
    path = _ficheiro(pessoa)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def listar_conversas(pessoa: str) -> list[dict[str, Any]]:
    with _lock:
        dados = _ler(pessoa)
    lista = [
        {"id": c["id"], "titulo": c["titulo"], "atualizada": c["atualizada"], "mensagens": len(c["mensagens"])}
        for c in dados["conversas"]
    ]
    return sorted(lista, key=lambda c: c["atualizada"], reverse=True)


def obter_conversa(pessoa: str, conversa_id: str) -> dict[str, Any] | None:
    with _lock:
        dados = _ler(pessoa)
    return next((c for c in dados["conversas"] if c["id"] == conversa_id), None)


def _acrescentar(pessoa: str, conversa_id: str | None, titulo: str, mensagens: list[dict[str, Any]],
                 a2a: dict[str, str] | None = None) -> dict[str, Any]:
    with _lock:
        dados = _ler(pessoa)
        conv = next((c for c in dados["conversas"] if c["id"] == conversa_id), None) if conversa_id else None
        if conv is None:
            conv = {"id": conversa_id or uuid.uuid4().hex[:16], "titulo": titulo[:80], "criada": _agora(),
                    "atualizada": _agora(), "mensagens": []}
            dados["conversas"].append(conv)
        conv["mensagens"].extend(mensagens)
        if a2a is not None:
            conv["a2a"] = a2a  # a conversa com a receção continua na mensagem seguinte
        conv["atualizada"] = _agora()
        _gravar(pessoa, dados)
        return conv


# --- receção ---------------------------------------------------------------------------
PEDIDOS = "fleet_pedidos"  # quantas mensagens a pessoa já escreveu nesta conversa


def _ocupada(tool_context: ToolContext) -> str:
    """Chave da área que está a tratar deste pedido."""
    return f"temp:fleet_ocupada:{tool_context.invocation_id}"


# --- ferramentas da receção: as mesmas na peça interna e no agente (fleet/builder.py) ---
def _ferramenta_areas(stages: str):
    async def areas_disponiveis() -> dict[str, Any]:
        """Lists the areas that can take requests: their name, what they handle and keywords.

        Returns:
            The areas you can pass requests to with perguntar_area.
        """
        try:
            lista = await _areas(stages)
        except Exception as e:  # noqa: BLE001
            return {"status": "error", "error": f"The areas can't be reached right now: {e}"}
        return {"status": "ok", "areas": [{k: a[k] for k in ("area", "trata", "exemplos", "palavras_chave") if k in a} for a in lista]}

    return areas_disponiveis

def _ferramenta_perguntar(events: Any, nome_rececao: str, stages: str):

    async def perguntar_area(area: str, pedido: str, tool_context: ToolContext, language: str = "") -> dict[str, Any]:
        """Passes the employee's request to an area. The employee gets the area's answer word for word.

        Args:
            area: area name, as returned by areas_disponiveis.
            pedido: the full request, with the context needed (the area doesn't see the chat). Keep the
                employee's own words, in the language they wrote them in: never translate them. Don't add
                instructions on how to answer, or on what to do if a part can't be answered.
            language: always give it: the language the employee wrote the question in, in English (e.g. "Portuguese").

        Returns:
            The area's answer.
        """
        # Uma área de cada vez: o principal dela pede o resto às outras. Duas ao mesmo tempo repetiam a resposta.
        estado, ocupada = tool_context.state, _ocupada(tool_context)
        if tratada := estado.get(ocupada):
            return {"status": "error", "error": (
                f"The {tratada} area already has the employee's whole message and asks the other areas itself. "
                "The employee gets its answer: there is nothing else to do.")}
        estado[ocupada] = area
        r = await _perguntar(area, pedido, tool_context, language)
        if r["status"] != "ok":
            estado[ocupada] = ""  # falhou: pode-se perguntar a outra
        elif r["response"].strip():
            entregar(tool_context, r["response"].strip())  # já revista pelo principal da área: vai tal e qual
        return r

    async def _perguntar(area: str, pedido: str, tool_context: ToolContext, language: str) -> dict[str, Any]:
        try:
            disponiveis = await _areas(stages)
        except Exception as e:  # noqa: BLE001
            return {"status": "error", "error": f"The areas can't be reached right now: {e}"}
        principal = _principal(area, disponiveis)
        if principal is None:
            nomes = ", ".join(a["area"] for a in disponiveis) or "none"
            return {"status": "error", "error": f"There is no area '{area}'. Areas: {nomes}"}
        card = await registry_client.get_card(principal, stages)
        if card is None:
            return {"status": "error", "error": f"The {area} area is not available right now."}
        config = getattr(tool_context, "run_config", None)
        nome, email = tool_context.state.get(PESSOA_NOME, ""), tool_context.state.get(PESSOA_EMAIL, "")
        quem = metadado(config, PESSOA_KEY) or (f"{nome} <{email}>" if nome else email)
        original = texto_de(getattr(tool_context, "user_content", None))
        # Uma parte da mensagem já foi gravada como resposta a uma pergunta: o resto segue como a receção o escreveu.
        gravou = bool(respostas.gravadas(tool_context))
        if original and not gravou and tool_context.state.get(PEDIDOS) == 1:
            # Primeira mensagem da conversa: a receção não sabe mais do que lá está, e ao passá-la por outras
            # palavras traduzia-a ou pedia coisas que a pessoa não perguntou.
            pedido = original
        mensagem = f"Request from {f'the employee {quem}' if quem else 'an employee'}, through the {DESCRICAO}:\n{pedido}"
        # A mensagem tal como foi escrita: a receção podia deixar uma parte de fora.
        if original and not gravou and original not in pedido:
            mensagem += f"\n\nThe employee's message, as they wrote it:\n{original}"
        process_id = current_process_id(tool_context)
        meta: dict[str, Any] = {CALLER_KEY: nome_rececao, CADEIA_KEY: ",".join([*cadeia_de_chamadas(config), nome_rececao]),
                                PESSOA_KEY: quem, CANAL_KEY: CANAL}
        if stages != STAGE_PRODUCAO or metadado(config, SIMULAR_KEY):
            meta[SIMULAR_KEY] = "1"
        if da_pessoa := lingua.da_pergunta(original) or lingua_valida(language):
            meta[LINGUA_KEY] = da_pessoa
        if process_id:
            meta[PROCESS_ID_KEY] = process_id
        chave, tarefa = f"a2a_context:{principal}", f"a2a_task:{principal}"
        events.log("chamada_agente", f"{principal}: {mensagem}", process_id=process_id)
        try:
            resposta, context_id, pergunta, _ = Resposta(*await enviar(card, pedido_a2a(
                mensagem, meta, tool_context.state.get(chave), tool_context.state.get(tarefa))))
        except Exception as e:  # noqa: BLE001
            events.log("erro_chamada_agente", f"{principal}: {e}", process_id=process_id)
            tool_context.state[tarefa] = ""
            if isinstance(e, Desistiu):
                tool_context.state[chave] = ""
            return {"status": "error", "error": f"The {area} area did not answer: {e}"}
        if context_id:
            tool_context.state[chave] = context_id  # a conversa com a área continua
        tool_context.state[tarefa] = pergunta
        events.log("resposta_agente", f"{principal}: {resposta}", process_id=process_id)
        areas_que_responderam(tool_context, [area])
        return {"status": "ok", "area": area, "response": resposta}

    return perguntar_area

def _ferramenta_sem_dono(events: Any, nome_rececao: str, stages: str):

    async def registar_sem_dono(pedido: str, tool_context: ToolContext, language: str = "") -> dict[str, Any]:
        """Logs a request that no area handles.

        Use it only for something the employee really asked, after areas_disponiveis shows that no area handles it.

        Args:
            pedido: what the employee asked, in their own words.
            language: always give it: the language the employee wrote in, in English (e.g. "Portuguese").

        Returns:
            status and what to do next.
        """
        estado = tool_context.state
        if tratada := estado.get(_ocupada(tool_context)):
            return {"status": "error", "error": (
                f"Not logged: the {tratada} area has the employee's whole message and logs what no area handles.")}
        try:
            await _areas(stages)
        except Exception as e:  # noqa: BLE001 - sem o registo não se sabe se há uma área para isto
            return {"status": "error", "error": f"Not logged: the areas can't be reached right now: {e}. Say so."}
        original = texto_de(getattr(tool_context, "user_content", None)) or pedido
        # A lista das áreas vem noutra língua, e o modelo às vezes seguia-a.
        na_lingua = lingua.da_pergunta(original) or lingua_valida(language) or "the language of their message"
        seguinte = orienta(estado, f"Write your whole reply in {na_lingua}: the employee wrote \"{original}\". Say that no area handles "
                    "this and that the request was logged, and what the areas do handle, translated if needed.").strip()
        chave = f"temp:fleet_sem_dono:{tool_context.invocation_id}"
        if not estado.get(chave):  # uma linha por mensagem
            estado[chave] = True
            detalhe, pid = pedido.strip(), current_process_id(tool_context) or ""
            events.log(pendentes.SEM_DONO, detalhe, tool_context=tool_context)
            if stages != STAGE_PRODUCAO:
                return {"status": "simulado", "o_que_faria": "Log the request as one that no area handles", **({"next": seguinte} if seguinte else {})}
            # Sem área: nenhuma o recebeu. O número do processo leva a quem pediu, na Monitorização.
            await asyncio.to_thread(pendentes.registar, pendentes.SEM_DONO, "", nome_rececao, detalhe, pid)
        return {"status": "ok", **({"next": seguinte} if seguinte else {})}

    return registar_sem_dono


def ferramentas(events: Any, nome: str, stages: str = STAGE_PRODUCAO) -> list[Any]:
    return [_ferramenta_areas(stages), _ferramenta_perguntar(events, nome, stages),
            _ferramenta_sem_dono(events, nome, stages)]


async def _areas(stages: str) -> list[dict[str, Any]]:
    return await (areas_em_producao() if stages == STAGE_PRODUCAO else areas_em_producao(stages))


def contar_mensagem(estado: Any) -> None:
    estado[PEDIDOS] = int(estado.get(PEDIDOS) or 0) + 1


class SemResposta(RuntimeError):
    """Nenhum agente respondeu. Quem escreveu vê um aviso de erro, e não uma resposta."""


class Chat:
    """As conversas guardadas e a receção interna do chat, que só serve até a outra ser aprovada."""

    def __init__(self, model: str | BaseLlm | None = None):
        if model is None:
            from .criador import DEFAULT_MODEL

            model = os.environ.get("FLEET_CHAT_MODEL") or os.environ.get("FLEET_DEFAULT_MODEL", DEFAULT_MODEL)
        self.events = get_event_logger(NOME)
        self.agent = LlmAgent(
            name=NOME,
            description=f"Reception of the {DESCRICAO}: passes each request to the right area.",
            model=resolve_model(model),
            instruction=INSTRUCAO.replace("{canal}", DESCRICAO),
            tools=ferramentas(self.events, NOME),
            generate_content_config=config_raciocinio(model, encaminha=True),
            before_agent_callback=self._antes,
            before_model_callback=self._antes_modelo,
            after_model_callback=self._depois_modelo,
            after_tool_callback=self._depois_ferramenta,
            after_agent_callback=self._depois,
        )
        self.runner = Runner(app_name=NOME, agent=self.agent, session_service=InMemorySessionService())

    # --- registo de eventos (como os outros agentes, com a entrada "chat") ---
    def _antes(self, callback_context):
        ensure_process_id(callback_context)
        callback_context.state[LAST_ANSWER_KEY] = ""
        contar_mensagem(callback_context.state)
        content = callback_context.user_content
        texto = " ".join(p.text for p in content.parts if p.text) if content and content.parts else ""
        self.events.log("pedido_recebido", f"via {CANAL}: {texto}", tool_context=callback_context)

    @staticmethod
    def _antes_modelo(callback_context, llm_request):
        """Se a resposta da área já foi entregue, é ela a resposta: não se chama o modelo."""
        if pronta := resposta_a_entregar(callback_context):
            callback_context.state[LAST_ANSWER_KEY] = pronta
            return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=pronta)]))
        return None

    @staticmethod
    def _depois_modelo(callback_context, llm_response):
        content = getattr(llm_response, "content", None)
        if content and content.parts:
            texto = " ".join(p.text for p in content.parts if p.text and not getattr(p, "thought", False))
            if texto.strip():
                callback_context.state[LAST_ANSWER_KEY] = texto.strip()

    def _depois_ferramenta(self, tool, args, tool_context, tool_response):
        status = tool_response.get("status", "ok") if isinstance(tool_response, dict) else "ok"
        resumo = ", ".join(f"{k}={str(v)[:60]}" for k, v in (args or {}).items())
        self.events.log("ferramenta", f"{tool.name} [{status}] {resumo}", tool_context=tool_context)

    def _depois(self, callback_context):
        self.events.log("resposta_enviada", callback_context.state.get(LAST_ANSWER_KEY, ""), tool_context=callback_context)

    # --- uma mensagem de uma pessoa ---
    async def pedido(self, pessoa: str, nome: str, texto: str, conversa_id: str) -> dict[str, Any]:
        """Passa um pedido pela receção, sem guardar conversa. Devolve a resposta, as
        ferramentas usadas, o process id, as áreas que responderam e o erro, se houve."""
        from .plataforma import conversar

        chave = chave_pessoa(pessoa)
        # A sessão ADK é a conversa, e é só desta pessoa (user_id).
        service = self.runner.session_service
        if await service.get_session(app_name=NOME, user_id=chave, session_id=conversa_id) is None:
            await service.create_session(
                app_name=NOME, user_id=chave, session_id=conversa_id,
                state={PESSOA_NOME: (nome or "").strip(), PESSOA_EMAIL: chave},
            )
        try:
            r = await conversar(self.runner, texto, conversa_id, chave)
        except Exception as e:  # noqa: BLE001
            logger.exception("The chat reception failed")
            r = {"resposta": "", "ferramentas": [], "process_id": None, "erro": str(e)}
        finally:
            self.events.flush()
        r["areas"] = [a for a in dict.fromkeys(
            f["args"].get("area", "") for f in r["ferramentas"]
            if f["nome"] == "perguntar_area" and f.get("status") == "ok"
        ) if a]
        return r

    async def mensagem(self, pessoa: str, nome: str, texto: str, conversa_id: str | None = None) -> dict[str, Any]:
        chave = chave_pessoa(pessoa)
        texto = texto.strip()
        if not texto:
            raise ValueError("Write a message.")
        if conversa_id and obter_conversa(chave, conversa_id) is None:
            raise LookupError("Conversation not found.")
        conversa_id = conversa_id or uuid.uuid4().hex[:16]
        enviada = {"de": "eu", "texto": texto, "em": _agora()}
        pessoa_ = f"{(nome or '').strip()} <{chave}>" if (nome or "").strip() else chave
        if card := await self._rececao():
            r = await self._pela_rececao(card, pessoa_, texto, obter_conversa(chave, conversa_id) or {})
        else:
            r = await self.pedido(chave, nome, texto, conversa_id)
        if not r["resposta"]:
            raise SemResposta(r.get("erro") or "no answer")
        recebida = {"de": "agente", "texto": r["resposta"], "em": _agora(), "process_id": r.get("process_id"), "areas": r["areas"]}
        conv = _acrescentar(chave, conversa_id, texto, [enviada, recebida], r.get("a2a"))
        return {"conversa": {k: conv[k] for k in ("id", "titulo", "atualizada")}, "mensagem": recebida}

    @staticmethod
    async def _rececao() -> dict[str, Any] | None:
        try:
            return await rececao_aprovada()
        except Exception as e:  # noqa: BLE001 - sem o registo não se chega a agente nenhum
            raise SemResposta(f"the registry can't be reached: {e}") from e

    async def _pela_rececao(self, card: dict[str, Any], pessoa: str, texto: str, conversa: dict[str, Any]) -> dict[str, Any]:
        """Passa a mensagem, por A2A, ao agente que é a receção do chat."""
        pid, antes = new_process_id(), conversa.get("a2a") or {}
        meta = {PESSOA_KEY: pessoa, CANAL_KEY: CANAL, PROCESS_ID_KEY: pid}
        if da_pessoa := lingua.da_pergunta(texto):
            meta[LINGUA_KEY] = da_pessoa
        pedido = pedido_a2a(texto, meta, antes.get("context"), antes.get("task"))
        try:
            # Espera mais do que a receção espera pela área: assim é ela que diz o que falhou.
            r = Resposta(*await enviar(card, pedido, CALL_TIMEOUT * 1.5))
        except Exception as e:  # noqa: BLE001
            logger.warning("The chat reception didn't answer (%s): %s", pid, e)
            raise SemResposta(str(e)) from e
        return {"resposta": r.texto.strip(), "process_id": pid, "areas": list(r.extra.get("areas") or []),
                "a2a": {"context": r.context_id or "", "task": r.pergunta}}
