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
  - Enquanto essa receção não estiver aprovada, o chat não responde: mostra o mesmo aviso de erro.
  - Se ninguém conseguiu responder, o portal mostra um aviso de erro (SemResposta). Nunca uma resposta escrita pela plataforma.
  - Cada mensagem é um processo novo (process id), que segue pelo A2A. Na
    Monitorização aparece com a entrada "chat".
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import cartoes, lingua, registry_client
from .a2a_tools import enviar, pedido_a2a
from .agent_card import e_rececao_do_chat
from .catalogo import STAGE_PRODUCAO
from .identidade import email_de
from .paths import home
from .process import CANAL_KEY, LINGUA_KEY, PESSOA_KEY, PROCESS_ID_KEY, new_process_id
from .protocolo import CALL_TIMEOUT, Resposta
from .texto import normalize

logger = logging.getLogger(__name__)

NOME = "rececao_chat"
CANAL = "chat"


# --- áreas em produção ---------------------------------------------------------------
async def areas_em_producao() -> list[dict[str, Any]]:
    """Áreas com agente principal em produção e o que tratam, pelos cartões A2A que estão no registo."""
    return await cartoes.areas_com_principal(STAGE_PRODUCAO)


async def rececao_aprovada() -> dict[str, Any] | None:
    """O cartão A2A da receção do chat que está em produção, ou None se ainda não há."""
    return next((e["card"] for e in await registry_client.listar(STAGE_PRODUCAO) if e_rececao_do_chat(e["card"])), None)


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
class SemResposta(RuntimeError):
    """Nenhum agente respondeu. Quem escreveu vê um aviso de erro, e não uma resposta."""


async def mensagem(pessoa: str, nome: str, texto: str, conversa_id: str | None = None) -> dict[str, Any]:
    chave = chave_pessoa(pessoa)
    texto = texto.strip()
    if not texto:
        raise ValueError("Write a message.")
    if conversa_id and obter_conversa(chave, conversa_id) is None:
        raise LookupError("Conversation not found.")
    conversa_id = conversa_id or uuid.uuid4().hex[:16]
    enviada = {"de": "eu", "texto": texto, "em": _agora()}
    pessoa_ = f"{(nome or '').strip()} <{chave}>" if (nome or "").strip() else chave
    try:
        card = await rececao_aprovada()
    except Exception as e:  # noqa: BLE001 - sem o registo não se chega a agente nenhum
        raise SemResposta(f"the registry can't be reached: {e}") from e
    if card is None:
        raise SemResposta("the chat reception isn't approved yet")
    r = await _pela_rececao(card, pessoa_, texto, obter_conversa(chave, conversa_id) or {})
    if not r["resposta"]:
        raise SemResposta("no answer")
    recebida = {"de": "agente", "texto": r["resposta"], "em": _agora(), "process_id": r["process_id"], "areas": r["areas"]}
    conv = _acrescentar(chave, conversa_id, texto, [enviada, recebida], r["a2a"])
    return {"conversa": {k: conv[k] for k in ("id", "titulo", "atualizada")}, "mensagem": recebida}


async def _pela_rececao(card: dict[str, Any], pessoa: str, texto: str, conversa: dict[str, Any]) -> dict[str, Any]:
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
