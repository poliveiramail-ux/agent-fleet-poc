"""Gatilhos: o que põe um agente de produção a trabalhar sozinho.

No agent.yaml:

    gatilhos:
      - tipo: email_novo          # cada email novo na caixa do RH é enviado ao agente
        intervalo_segundos: 60    # de quanto em quanto tempo verifica (omissão 60)

Só corre na cópia de produção: em teste, o utilizador cola o email na sandbox.
Cada email é marcado com a etiqueta "agentes-recebido" antes de ser entregue,
para não ser tratado duas vezes; o agente responde com a ferramenta
email_responder (que o marca como lido).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from .catalogo import STAGE_PRODUCAO, resumo_email

if TYPE_CHECKING:
    from .plataforma import Plataforma

logger = logging.getLogger(__name__)

ETIQUETA = "agentes-recebido"
TIPOS_GATILHO = {"email_novo": "When a new email arrives in the HR inbox"}


def texto_email(email: dict[str, Any]) -> str:
    return (
        "A new email arrived in the HR inbox. Handle it and reply to the sender with "
        "responder_email, in the language of the email.\n\n"
        f"email_id: {email['email_id']}\nFrom: {email['de']}\nSubject: {email['assunto']}\n"
        f"Data: {email['data']}\n\n{email['texto']}"
    )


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
    out = []
    for m in ids:
        msg = gmail.users().messages().get(userId="me", id=m["id"], format="full").execute()
        gmail.users().messages().modify(userId="me", id=m["id"], body={"addLabelIds": [label]}).execute()
        out.append(resumo_email(msg))
    return out


async def ciclo_gatilhos(plataforma: Plataforma, passo: float = 5) -> None:
    ultimo: dict[str, float] = {}
    while True:
        await asyncio.sleep(passo)
        for (nome, stage), inst in list(plataforma.instancias.items()):
            if stage != STAGE_PRODUCAO:
                continue
            for g in inst.fleet_agent.config.gatilhos:
                if g.get("tipo") != "email_novo":
                    continue
                intervalo = float(g.get("intervalo_segundos", 60))
                if time.time() - ultimo.get(nome, 0) < intervalo:
                    continue
                ultimo[nome] = time.time()
                try:
                    emails = await asyncio.to_thread(novos_emails)
                except Exception as e:  # noqa: BLE001
                    logger.warning("email_novo trigger of %s: %s", nome, e)
                    continue
                for email in emails:
                    logger.info("Email %s entregue a %s", email["assunto"], nome)
                    try:
                        await plataforma.perguntar(nome, STAGE_PRODUCAO, texto_email(email), user_id="gatilho")
                    except Exception:  # noqa: BLE001
                        logger.exception("Failed to handle email %s in %s", email["email_id"], nome)
