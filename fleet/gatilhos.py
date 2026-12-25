"""Gatilhos: o que põe um agente de produção a trabalhar sozinho.

No agent.yaml:

    gatilhos:
      - tipo: email_novo          # cada email novo na caixa do RH é enviado ao agente
        intervalo_segundos: 60    # de quanto em quanto tempo verifica (omissão 60)

Só corre na cópia de produção: em teste, o utilizador cola o email na sandbox.
Cada email é marcado com a etiqueta "agentes-recebido" antes de ser entregue,
para não ser tratado duas vezes.

A caixa é vigiada por UM agente (vigia): a receção da caixa (papel "rececao", fleet/areas.py),
assim que está em produção. Ela escolhe a área dona do pedido pelos cartões A2A e passa-o ao
principal dessa área, com o nome e o email de quem escreveu. O que ela responde é enviado pela
plataforma como resposta ao email.

Enquanto a receção não estiver aprovada, continua a vigiar a caixa o agente que já tinha o gatilho,
e quem distribui é uma receção interna ("rececao_email", como a do chat). Sem áreas em
produção, o email vai a esse agente, que responde com email_responder.

A um email automático (uma resposta de férias, por exemplo) não se responde: a outra caixa podia responder outra vez, sem fim.
Fica por ler, para uma pessoa.

Uma resposta a um email de um processo não passa por aqui: volta ao pedido que a esperava (fleet/entradas.py).
"""

from __future__ import annotations

import asyncio
import logging
import time
from email.utils import parseaddr
from typing import TYPE_CHECKING, Any

from . import entradas
from .catalogo import STAGE_PRODUCAO, resumo_email
from .identidade import email_de
from .process import CANAL_KEY, PESSOA_KEY

if TYPE_CHECKING:
    from .plataforma import Plataforma

logger = logging.getLogger(__name__)

ETIQUETA = "agentes-recebido"
RECECAO = "rececao_email"
CANAL = "email inbox"
TIPOS_GATILHO = {"email_novo": "When a new email arrives in the HR inbox"}


def texto_email(email: dict[str, Any]) -> str:
    return (
        "A new email arrived in the HR inbox. Handle it and reply to the sender with "
        "responder_email, in the language of the email.\n\n"
        f"email_id: {email['email_id']}\nFrom: {email['de']}\nSubject: {email['assunto']}\n"
        f"Data: {email['data']}\n\n{email['texto']}"
    )


def pedido_email(email: dict[str, Any]) -> str:
    """O que a receção recebe: o email como o colaborador o escreveu."""
    return f"Subject: {email['assunto']}\n\n{email['texto']}"


_rececao: dict[str, Any] = {}


async def rececao(plataforma: Plataforma | None = None):
    """A receção do email (criada uma vez), ou None se não há áreas em produção."""
    from .chat import Chat, areas_em_producao

    if not await areas_em_producao():
        return None
    if "r" not in _rececao:
        fabrica = getattr(plataforma, "model_factory", None)
        _rececao["r"] = Chat(fabrica(RECECAO, STAGE_PRODUCAO) if fabrica else None,
                             nome=RECECAO, canal=CANAL, descricao_canal="HR email inbox")
    return _rececao["r"]


def _da_rececao(inst: Any) -> bool:
    return inst is not None and inst.fleet_agent.config.papel == "rececao"


def vigia(plataforma: Plataforma) -> tuple[str, float] | None:
    """O agente em produção que vigia a caixa e de quanto em quanto tempo, ou None.

    É só um, mesmo que vários tenham o gatilho: a receção da caixa, se já estiver aprovada.
    """
    com_gatilho = [
        (not _da_rececao(inst), nome, float(g.get("intervalo_segundos", 60)))
        for (nome, stage), inst in list(plataforma.instancias.items()) if stage == STAGE_PRODUCAO
        for g in inst.fleet_agent.config.gatilhos if g.get("tipo") == "email_novo"
    ]
    return min(com_gatilho)[1:] if com_gatilho else None


async def _pela_rececao(plataforma: Plataforma, nome: str, email: dict[str, Any]) -> tuple[dict[str, Any], Any]:
    """Entrega o email ao agente de receção da caixa. Devolve a resposta e o registo de eventos dele."""
    pessoa, endereco = parseaddr(email["de"])
    if not email_de(endereco):
        raise ValueError(f"The sender has no valid email address: {email['de']}")
    quem = f"{pessoa} <{email_de(endereco)}>" if pessoa else email_de(endereco)
    logger.info("Email %s handed to %s", email["email_id"], nome)
    eventos = plataforma.instancias[(nome, STAGE_PRODUCAO)].fleet_agent.events
    out = await plataforma.perguntar(
        nome, STAGE_PRODUCAO, f"Email from {quem}\n{pedido_email(email)}", user_id="gatilho",
        meta={PESSOA_KEY: quem, CANAL_KEY: CANAL})
    return out, eventos


async def entregar(plataforma: Plataforma, dono: str, email: dict[str, Any]) -> dict[str, Any]:
    """Trata um email novo: pela receção e pelo principal da área, ou pelo agente que vigia a caixa."""
    import uuid

    from .catalogo import marcar_lido, responder_no_gmail

    if await asyncio.to_thread(entradas.e_resposta_de_um_processo, email):
        logger.info("Email %s belongs to a request already going on", email["email_id"])
        try:
            await asyncio.to_thread(marcar_lido, email["email_id"])
        except Exception as e:  # noqa: BLE001
            logger.warning("Email %s was used but stays unread: %s", email["email_id"], e)
        return {"processo": True}
    if email.get("automatico"):
        logger.info("Email %s is automatic: not answered, left unread for a person", email["email_id"])
        return {"automatico": True}
    if _da_rececao(plataforma.instancias.get((dono, STAGE_PRODUCAO))):
        out, eventos = await _pela_rececao(plataforma, dono, email)
    elif (r := await rececao(plataforma)) is None:
        logger.info("Email %s entregue a %s", email["assunto"], dono)
        return await plataforma.perguntar(dono, STAGE_PRODUCAO, texto_email(email), user_id="gatilho")
    else:
        nome, endereco = parseaddr(email["de"])
        logger.info("Email %s entregue à receção do email", email["assunto"])
        out = await r.pedido(endereco or email["de"], nome, pedido_email(email), conversa_id=uuid.uuid4().hex[:16])
        eventos = r.events
    if not out.get("resposta"):
        logger.warning("Email %s: no answer from the areas (%s); left for a person", email["email_id"], out.get("erro"))
        return out
    envio = await asyncio.to_thread(responder_no_gmail, email["email_id"], out["resposta"])
    eventos.log("email_respondido" if envio["status"] == "ok" else "erro",
                f"{parseaddr(envio.get('para', ''))[1] or envio.get('erro', '')}: {envio.get('assunto', '')}",
                process_id=out.get("process_id"))
    eventos.flush()
    return {**out, "envio": envio}


def _label_id(gmail) -> str:
    labels = gmail.users().labels().list(userId="me").execute().get("labels", [])
    for label in labels:
        if label["name"] == ETIQUETA:
            return label["id"]
    created = gmail.users().labels().create(
        userId="me", body={"name": ETIQUETA, "labelListVisibility": "labelShow"}
    ).execute()
    return created["id"]


def novos_emails(maximo: int = 5) -> list[dict[str, Any]]:
    """Emails por ler e ainda não entregues; marca-os já como entregues."""
    from .google_workspace import gmail_service

    gmail = gmail_service()
    label = _label_id(gmail)
    ids = gmail.users().messages().list(
        userId="me", q=f"in:inbox is:unread -label:{ETIQUETA}", maxResults=maximo
    ).execute().get("messages", [])
    proprio = gmail.users().getProfile(userId="me").execute()["emailAddress"].lower() if ids else ""
    out = []
    for m in ids:
        msg = gmail.users().messages().get(userId="me", id=m["id"], format="full").execute()
        gmail.users().messages().modify(userId="me", id=m["id"], body={"addLabelIds": [label]}).execute()
        email = resumo_email(msg)
        if parseaddr(email["de"])[1].lower() == proprio:  # escrito pela plataforma: responder-lhe era falar sozinha, sem fim
            logger.info("Email %s was sent from this inbox: ignored", m["id"])
            continue
        out.append(email)
    return out


async def ciclo_gatilhos(plataforma: Plataforma, passo: float = 5) -> None:
    from .chat import areas_em_producao

    ultimo = 0.0
    while True:
        await asyncio.sleep(passo)
        quem = vigia(plataforma)
        if quem is None or time.time() - ultimo < quem[1]:
            continue
        nome = quem[0]
        ultimo = time.time()
        try:
            await areas_em_producao()  # sem registo, os emails ficam por ler e tenta-se depois
            emails = await asyncio.to_thread(novos_emails)
        except Exception as e:  # noqa: BLE001
            logger.warning("email_novo trigger of %s: %s", nome, e)
            continue
        for email in emails:
            try:
                await entregar(plataforma, nome, email)
            except Exception:  # noqa: BLE001
                logger.exception("Failed to handle email %s in %s", email["email_id"], nome)
