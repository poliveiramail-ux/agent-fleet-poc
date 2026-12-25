"""A chave da plataforma: só quem a tem fala com os agentes e com o servidor de ferramentas.

Os agentes acreditam nos metadados A2A de um pedido (quem o fez, se é um passo de um processo...), por isso
um pedido só é aceite se vier de uma parte da plataforma. Prova-o com a chave, no cabeçalho HTTP
"Authorization: Bearer <chave>", como o cartão A2A de cada agente declara (securitySchemes).
Ficam abertos o cartão A2A, que é público no protocolo, e o /health.

A chave vem de FLEET_A2A_KEY ou, sem ela, do ficheiro .a2a-key na pasta da plataforma (FLEET_HOME), que os
contentores partilham. O primeiro que precisar dela cria-o. Para a mudar: apagar o ficheiro e reiniciar tudo.

A chave só é enviada para endereços da plataforma. Um cartão de fora que peça o mesmo esquema não a recebe.
Endereços além dos habituais: FLEET_A2A_HOSTS (separados por vírgulas).
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import secrets
import time
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .paths import home

logger = logging.getLogger(__name__)

ESQUEMA = "fleetKey"
CARTAO = "/.well-known/agent-card.json"
HOSTS = {"localhost", "127.0.0.1", "::1", "portal", "executor", "mcp"}


def chave() -> str:
    return os.environ.get("FLEET_A2A_KEY", "").strip() or _do_ficheiro(home() / ".a2a-key")


@lru_cache(maxsize=4)
def _do_ficheiro(ficheiro: Path) -> str:
    try:
        # O_EXCL: se dois contentores arrancarem ao mesmo tempo, só um a cria.
        fd = os.open(ficheiro, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(secrets.token_urlsafe(32))
    for _ in range(40):  # o outro contentor pode ainda estar a escrevê-la
        if valor := ficheiro.read_text(encoding="utf-8").strip():
            return valor
        time.sleep(0.05)
    raise RuntimeError(f"{ficheiro} is empty: delete it and restart, and the platform creates a new key")


def no_cartao() -> dict[str, Any]:
    """Os campos do cartão A2A que dizem a quem chama que é preciso a chave."""
    return {
        "securitySchemes": {ESQUEMA: {"httpAuthSecurityScheme": {
            "scheme": "Bearer", "description": "Key of the Agent Fleet platform"}}},
        "securityRequirements": [{"schemes": {ESQUEMA: {}}}],
    }


def cabecalho() -> dict[str, str]:
    return {"Authorization": f"Bearer {chave()}"}


def _da_plataforma(url: str) -> bool:
    extra = [*os.environ.get("FLEET_A2A_HOSTS", "").split(","), os.environ.get("FLEET_PUBLIC_HOST", "")]
    return (urlsplit(url).hostname or "") in HOSTS | {h.strip().lower() for h in extra if h.strip()}


def cabecalhos_para(card: dict[str, Any]) -> dict[str, str]:
    """O que juntar a um pedido A2A ao agente deste cartão: a chave, se ele for da plataforma."""
    if ESQUEMA not in (card.get("securitySchemes") or {}):
        return {}
    urls = [str(i.get("url", "")) for i in card.get("supportedInterfaces") or []]
    if not urls or not all(map(_da_plataforma, urls)):
        logger.warning("Key not sent to '%s': %s is not an address of the platform (FLEET_A2A_HOSTS)", card.get("name"), urls)
        return {}
    return cabecalho()


def autorizado(scope: dict[str, Any]) -> bool:
    """Este pedido HTTP pode passar? Sem chave, só para ler o cartão ou o /health."""
    if scope["method"] in ("GET", "HEAD") and (scope["path"].endswith(CARTAO) or scope["path"] in ("/", "/health")):
        return True
    dados = [v for k, v in scope["headers"] if k.lower() == b"authorization"]
    esquema, _, valor = (dados[0] if len(dados) == 1 else b"").partition(b" ")
    return esquema.lower() == b"bearer" and hmac.compare_digest(valor.strip(), chave().encode())


async def recusar(send) -> None:
    logger.warning("Request without the platform's key refused")
    corpo = json.dumps({"error": "This address only answers the Agent Fleet platform: the key is missing or wrong."}).encode()
    await send({"type": "http.response.start", "status": 401,
                "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")]})
    await send({"type": "http.response.body", "body": corpo})


def proteger(app):
    """Envolve uma app ASGI: um pedido HTTP sem a chave não chega lá."""

    async def protegida(scope, receive, send) -> None:
        if scope["type"] == "lifespan" or (scope["type"] == "http" and autorizado(scope)):
            await app(scope, receive, send)
        elif scope["type"] == "http":
            await recusar(send)
        else:  # websocket: nada aqui os usa
            await send({"type": "websocket.close", "code": 1008})

    return protegida
