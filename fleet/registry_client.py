"""Cliente do registo de agentes: auto-registo do agente e descoberta de outros agentes.

Dois registos possíveis (FLEET_REGISTRY no .env):
  agent_registry  (omissão) o Google Agent Registry, na nuvem (fleet/agent_registry.py)
  local           o nosso registo (registry/app.py), sem nuvem: usado pelos testes
                  automáticos e para trabalhar sem ligação
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import httpx

logger = logging.getLogger(__name__)

PRODUCAO = "producao"
LOCAL = "local"
AGENT_REGISTRY = "agent_registry"


def backend() -> str:
    value = os.environ.get("FLEET_REGISTRY", AGENT_REGISTRY).strip().lower()
    return LOCAL if value == LOCAL else AGENT_REGISTRY


def heartbeat_seconds() -> float:
    default = "30" if backend() == LOCAL else "300"
    return float(os.environ.get("FLEET_HEARTBEAT_SECONDS", default))


def registry_url() -> str:
    """URL do registo local, ou a página do Agent Registry na consola."""
    if backend() == AGENT_REGISTRY:
        from . import agent_registry

        try:
            return agent_registry.console_url()
        except RuntimeError:
            return "Agent Registry (defina GOOGLE_CLOUD_PROJECT)"
    return os.environ.get("FLEET_REGISTRY_URL", "http://localhost:8000").rstrip("/")


def _stage_list(stages: str) -> list[str]:
    return [s.strip() for s in stages.split(",") if s.strip()]


async def register(card: dict[str, Any], url: str | None = None, stage: str = PRODUCAO) -> bool:
    if backend() == AGENT_REGISTRY:
        from . import agent_registry

        return await agent_registry.register(card, stage)
    url = url or registry_url()
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            r = await client.post(f"{url}/agents", json=card, params={"stage": stage})
            r.raise_for_status()
        return True
    except httpx.HTTPError as e:
        logger.warning("Could not register '%s' at %s: %s", card["name"], url, e)
        return False


async def unregister(name: str, url: str | None = None, stage: str = PRODUCAO) -> None:
    if backend() == AGENT_REGISTRY:
        from . import agent_registry

        await agent_registry.unregister(name, stage)
        return
    url = url or registry_url()
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            await client.delete(f"{url}/agents/{name}", params={"stage": stage})
    except httpx.HTTPError as e:
        logger.warning("Could not remove '%s' from the registry: %s", name, e)


async def keep_registered(
    card: dict[str, Any], url: str | None = None, stage: str = PRODUCAO
) -> None:
    """Regista e volta a confirmar periodicamente.

    Se o registo reiniciar, ou alguém apagar a entrada, o agente volta a aparecer
    na verificação seguinte, sem intervenção.
    """
    registered = False
    while True:
        ok = await register(card, url, stage)
        if ok and not registered:
            logger.info("Agent '%s' (%s) registered at %s", card["name"], stage, registry_url())
        registered = ok
        await asyncio.sleep(heartbeat_seconds() if ok else 15)


async def search(query: str, stages: str = PRODUCAO) -> list[dict[str, Any]]:
    """stages: "producao", ou "teste,producao" para uma cópia de teste ver também os agentes em teste."""
    if backend() == AGENT_REGISTRY:
        from . import agent_registry

        return await agent_registry.search(query, _stage_list(stages))
    async with httpx.AsyncClient(timeout=5) as client:
        r = await client.get(
            f"{registry_url()}/agents/search", params={"q": query, "stage": stages}
        )
        r.raise_for_status()
        return r.json()


async def listar(stages: str = PRODUCAO) -> list[dict[str, Any]]:
    """Todos os agentes registados nessas fases ({"card", "stage"}), cada um uma vez: na primeira fase pedida."""
    if backend() == AGENT_REGISTRY:
        from . import agent_registry

        return await agent_registry.search("", _stage_list(stages))
    async with httpx.AsyncClient(timeout=5) as client:
        r = await client.get(f"{registry_url()}/agents", params={"stage": stages})
        r.raise_for_status()
    fases = _stage_list(stages)
    out: dict[str, dict[str, Any]] = {}
    for e in sorted(r.json(), key=lambda e: fases.index(e["stage"])):
        out.setdefault(e["card"]["name"], e)
    return list(out.values())


def limpar_cache() -> None:
    """Esquece cartões e pesquisas em memória (ex.: um agente que deixou de responder)."""
    if backend() == AGENT_REGISTRY:
        from . import agent_registry

        agent_registry.limpar_cache()


async def get_card(name: str, stages: str = PRODUCAO) -> dict[str, Any] | None:
    if backend() == AGENT_REGISTRY:
        from . import agent_registry

        return await agent_registry.get_card(name, _stage_list(stages))
    async with httpx.AsyncClient(timeout=5) as client:
        r = await client.get(f"{registry_url()}/agents/{name}", params={"stage": stages})
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()["card"]
