"""Pedidos a sério que chegam por chat ou email, e os emails de um processo.

Quem reconhece que um pedido começa um processo é o agente principal da área dona. A receção (chat ou email)
encontra a área pelo cartão dele no registo, que apresenta os processos em produção como skills.

Só o portal escreve nas execuções (fleet/execucao.py), mas os principais, as ferramentas de email e a caixa de
entrada correm noutros contentores. Por isso deixam aqui um ficheiro, e o portal trata-os por ordem de chegada. Se o
portal estiver parado, esperam por ele. Cada um é apagado depois de tratado, e tratá-lo duas vezes não faz mal.

  pedido    começar um processo; o número é dado logo, para a pessoa o receber na resposta
  enviado   um passo de um processo enviou um email: a resposta dessa pessoa pertence a esse pedido
  recebido  chegou uma resposta a um desses emails: retoma o passo que está à espera dela
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from email.utils import parseaddr
from pathlib import Path
from typing import Any

from google.adk.tools import ToolContext

from .ciclo import agora
from .paths import home
from .process import CANAL_KEY, CONSULTA_KEY, PASSO_KEY, PESSOA_KEY, SIMULAR_KEY, metadado, new_process_id

logger = logging.getLogger(__name__)

PEDIDO, ENVIADO, RECEBIDO = "pedido", "enviado", "recebido"
NUMERO = re.compile(r"\bproc-[0-9a-f]{12}\b")
A_CADA = 2  # segundos


def pasta() -> Path:
    return home() / "entradas"


def _deixar(tipo: str, **dados: Any) -> None:
    pasta().mkdir(parents=True, exist_ok=True)
    f = pasta() / f"{time.time_ns()}-{uuid.uuid4().hex[:6]}.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps({"tipo": tipo, "em": agora(), **dados}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(f)


def _por_tratar() -> list[tuple[Path, dict[str, Any]]]:
    out = []
    for f in sorted(pasta().glob("*.json")) if pasta().is_dir() else []:
        try:
            out.append((f, json.loads(f.read_text(encoding="utf-8"))))
        except FileNotFoundError:
            continue  # o portal acabou de o tratar
    return out


# --- o que o portal faz -------------------------------------------------------------------
async def tratar() -> None:
    """Trata o que chegou. Corre no event loop do portal, como tudo o que muda uma execução."""
    from . import execucao, pendentes

    for f, x in _por_tratar():
        try:
            if x["tipo"] == PEDIDO:
                try:
                    execucao.comecar_a_serio(x["processo"], x["pedido"], x["por"], id_=x["id"], canal=x["canal"], email=x["email"])
                except KeyError:
                    raise
                except (execucao.NaoPode, LookupError) as e:  # saiu de produção entretanto: uma pessoa que veja
                    await asyncio.to_thread(pendentes.registar, pendentes.TRIAGEM, x["area"], x["agente"],
                                            f"{x['por']} {x['email']}: {x['pedido']} | {e}", x["id"])
            elif x["tipo"] == ENVIADO:
                execucao.email_enviado(x["id"], x["passo"], x["para"])
            else:
                execucao.email_recebido(x["id"], x["de"], x["texto"], x["automatico"])
        except Exception as e:  # noqa: BLE001 - fica guardado, sem travar os seguintes
            if type(e) is LookupError:
                logger.warning("Email of a request that no longer exists: %s", x["id"])
                f.unlink(missing_ok=True)
                continue
            logger.exception("Could not handle %s", f.name)
            f.replace(f.with_suffix(".erro"))
            continue
        f.unlink(missing_ok=True)


async def ciclo_entradas() -> None:
    while True:
        try:
            await tratar()
        except Exception:  # noqa: BLE001
            logger.exception("Could not read what arrived")
        await asyncio.sleep(A_CADA)


# --- emails de um processo --------------------------------------------------------------------
def numero_do_passo(tool_context: Any) -> str:
    """O número do pedido, quando a ferramenta está a ser usada num passo de um processo; senão ""."""
    estado = tool_context.state if tool_context is not None else {}
    return str(estado.get("process_id") or "") if estado.get(PASSO_KEY) else ""


def anotar_enviado(tool_context: Any, para: str) -> None:
    if numero := numero_do_passo(tool_context):
        _deixar(ENVIADO, id=numero, passo=int(tool_context.state[PASSO_KEY]), para=parseaddr(para)[1].lower())


def e_resposta_de_um_processo(email: dict[str, Any]) -> bool:
    """Se o email responde a um pedido em curso, entrega-o a esse pedido.

    Só conta quem o pedido conhece: a pessoa que o fez, ou alguém a quem ele escreveu. O número sozinho não chega.
    """
    from . import execucao

    de = parseaddr(email["de"])[1].lower()
    for numero in dict.fromkeys(NUMERO.findall(f"{email['assunto']}\n{email['texto']}")):
        try:
            ex = execucao.ler(numero)
        except LookupError:
            continue
        conhecidos = {ex.get("email"), *(x["para"] for x in ex.get("enviados") or []),
                      *(x["para"] for _, x in _por_tratar() if x["tipo"] == ENVIADO and x["id"] == numero)}
        if de and de in conhecidos and execucao.a_serio(ex) and not ex.get("fim"):
            anexos = email.get("anexos") or []
            texto = email["texto"] + (f"\n[Attachments, which the platform doesn't read: {', '.join(anexos)}]" if anexos else "")
            _deixar(RECEBIDO, id=numero, de=de, texto=texto, automatico=bool(email.get("automatico")))
            return True
    return False


# --- o que o agente principal da área dona pode fazer --------------------------------------------
INSTRUCAO = """
PROCESSES of your area. Each one is a sequence of steps that the platform runs, with other agents, other areas and people who approve:
{lista}
- When the person is clearly asking to have one of these done now, start it with comecar_processo, instead of passing the work to
  specialists. If they are only asking about it, or it is not clear, don't start it: answer or ask.
- If they didn't say who or what it is for, ask before you start it. Never make data up.
- Give the person the number you get and say that it was started, not that it is done.
- When a specialist answers that the work is part of one of these processes, nothing was done: never say it was. Start the process if that is
  what the person wants.
- When the message is about a request that already has a number (proc-...), use estado_do_pedido. Don't start another one.
""".strip()


def instrucao(lista: list[dict[str, str]]) -> str:
    # O ADK troca {x} nas instruções pelo estado da sessão: os textos das pessoas não podem ter chavetas.
    return INSTRUCAO.format(lista="\n".join(f"- {p['nome']}: {p['titulo']}. {p['descricao']}".replace("{", "(").replace("}", ")")
                                            for p in lista))


def ferramentas(agente: str, area: str, lista: list[dict[str, str]], eventos: Any) -> list[Any]:
    def comecar_processo(processo: str, pedido: str, tool_context: ToolContext) -> dict[str, Any]:
        """Starts one of your area's processes, for real. The platform runs its steps from here on.

        Args:
            processo: name of the process, as in your list.
            pedido: the full request, with every name, date and detail the person gave. Nothing made up.

        Returns:
            The number of the request, to give to the person.
        """
        p = next((p for p in lista if processo in (p["nome"], p["titulo"])), None)
        if p is None:
            return {"status": "error", "error": f"No such process. Yours: {', '.join(x['nome'] for x in lista)}"}
        config = getattr(tool_context, "run_config", None)
        if metadado(config, PASSO_KEY) or metadado(config, CONSULTA_KEY):
            return {"status": "error", "error": "This message is part of a process that is already running: it can't start another."}
        if metadado(config, SIMULAR_KEY):
            return {"status": "simulado", "o_que_faria": f"Start the process {p['titulo']}"}
        chave = "processos_comecados"
        feitos = dict(tool_context.state.get(chave) or {})
        marca = f"{p['nome']}|{' '.join(pedido.lower().split())}"
        if marca in feitos:
            return {"status": "ok", "numero": feitos[marca], "nota": "It had already been started in this conversation, with this number."}
        numero = new_process_id()
        nome, email = parseaddr(metadado(config, PESSOA_KEY))
        if "@" not in email:
            return {"status": "error", "error": "Not started: people are recognised by their email, and this person didn't come with one. "
                    "Ask them to write again after identifying themselves with their email."}
        _deixar(PEDIDO, id=numero, processo=p["nome"], pedido=pedido, por=nome or email or agente, email=email.lower(),
                canal=metadado(config, CANAL_KEY) or f"agent {agente}", agente=agente, area=area)
        tool_context.state[chave] = {**feitos, marca: numero}
        eventos.log("processo_comecado", f"{p['titulo']}: {numero}", tool_context=tool_context)
        return {"status": "ok", "numero": numero, "nota": "Started. The steps that depend on people can take days."}

    def estado_do_pedido(numero: str, tool_context: ToolContext) -> dict[str, Any]:
        """Says how a request that was started earlier is going. Only for the person who made it.

        Args:
            numero: the number of the request (proc-...).

        Returns:
            Its steps, and who it is waiting for. Say it only in the language of the person, without these English words.
        """
        from . import execucao

        email = parseaddr(metadado(getattr(tool_context, "run_config", None), PESSOA_KEY))[1].lower()
        if email and any(x["id"] == numero and x.get("email") == email for _, x in _por_tratar() if x["tipo"] == PEDIDO):
            return {"status": "ok", "estado": "received, about to start"}
        try:
            ex = execucao.ler(numero)
        except LookupError:
            ex = {}
        if not email or ex.get("email") != email:
            return {"status": "error", "error": "This person has no request with that number."}
        return {"status": "ok", **execucao.para_quem_pediu(ex)}

    return [comecar_processo, estado_do_pedido]
