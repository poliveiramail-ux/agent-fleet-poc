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


async def register(card: dict[str, Any], url: str | None = None) -> bool:
    url = url or registry_url()
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            r = await client.post(f"{url}/agents", json=card)
            r.raise_for_status()
        return True
    except httpx.HTTPError as e:
        logger.warning("Não foi possível registar '%s' em %s: %s", card["name"], url, e)
        return False


async def unregister(name: str, url: str | None = None) -> None:
    url = url or registry_url()
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            await client.delete(f"{url}/agents/{name}")
    except httpx.HTTPError as e:
        logger.warning("Não foi possível retirar '%s' do registo: %s", name, e)


async def keep_registered(card: dict[str, Any], url: str | None = None) -> None:
    """Regista e volta a registar periodicamente (heartbeat).

    Se o registo reiniciar ou o agente arrancar antes dele, o agente aparece
    lá no heartbeat seguinte, sem intervenção.
    """
    url = url or registry_url()
    registered = False
    while True:
        ok = await register(card, url)
        if ok and not registered:
            logger.info("Agente '%s' registado em %s", card["name"], url)
        registered = ok
        await asyncio.sleep(HEARTBEAT_SECONDS)


async def search(query: str) -> list[dict[str, Any]]:
    async with httpx.AsyncClient(timeout=5) as client:
        r = await client.get(f"{registry_url()}/agents/search", params={"q": query})
        r.raise_for_status()
        return r.json()


async def get_card(name: str) -> dict[str, Any] | None:
    async with httpx.AsyncClient(timeout=5) as client:
        r = await client.get(f"{registry_url()}/agents/{name}")
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()["card"]
