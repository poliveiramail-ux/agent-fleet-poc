"""Cliente do registo A2A: auto-registo do agente e descoberta de outros agentes."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import httpx

logger = logging.getLogger(__name__)

HEARTBEAT_SECONDS = float(os.environ.get("FLEET_HEARTBEAT_SECONDS", "30"))


def registry_url() -> str:
    return os.environ.get("FLEET_REGISTRY_URL", "http://localhost:8000").rstrip("/")


PRODUCAO = "producao"


async def register(card: dict[str, Any], url: str | None = None, stage: str = PRODUCAO) -> bool:
    url = url or registry_url()
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            r = await client.post(f"{url}/agents", json=card, params={"stage": stage})
            r.raise_for_status()
        return True
    except httpx.HTTPError as e:
        logger.warning("Não foi possível registar '%s' em %s: %s", card["name"], url, e)
        return False


async def unregister(name: str, url: str | None = None, stage: str = PRODUCAO) -> None:
    url = url or registry_url()
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            await client.delete(f"{url}/agents/{name}", params={"stage": stage})
    except httpx.HTTPError as e:
        logger.warning("Não foi possível retirar '%s' do registo: %s", name, e)


async def keep_registered(
    card: dict[str, Any], url: str | None = None, stage: str = PRODUCAO
) -> None:
    """Regista e volta a registar periodicamente (heartbeat).

    Se o registo reiniciar ou o agente arrancar antes dele, o agente aparece
    lá no heartbeat seguinte, sem intervenção.
    """
    url = url or registry_url()
    registered = False
    while True:
        ok = await register(card, url, stage)
        if ok and not registered:
            logger.info("Agente '%s' (%s) registado em %s", card["name"], stage, url)
        registered = ok
        await asyncio.sleep(HEARTBEAT_SECONDS)


async def search(query: str, stages: str = PRODUCAO) -> list[dict[str, Any]]:
    """stages: "producao", ou "teste,producao" para uma cópia de teste ver também os agentes em teste."""
    async with httpx.AsyncClient(timeout=5) as client:
        r = await client.get(
            f"{registry_url()}/agents/search", params={"q": query, "stage": stages}
        )
        r.raise_for_status()
        return r.json()


async def get_card(name: str, stages: str = PRODUCAO) -> dict[str, Any] | None:
    async with httpx.AsyncClient(timeout=5) as client:
        r = await client.get(f"{registry_url()}/agents/{name}", params={"stage": stages})
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()["card"]
