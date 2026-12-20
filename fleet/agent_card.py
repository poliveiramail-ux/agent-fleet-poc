"""Gera o Agent Card A2A de um agente a partir do agent.yaml e das skills incluídas."""

from __future__ import annotations

import re
from typing import Any

from a2a.client.card_resolver import parse_agent_card
from a2a.types import AgentCard

from .config import AgentConfig
from .skills import LoadedSkill

A2A_PROTOCOL_VERSION = "1.0"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")


def build_card_dict(cfg: AgentConfig, skills: list[LoadedSkill]) -> dict[str, Any]:
    """Agent Card em JSON (formato A2A 1.0), pronto a enviar para o registo."""
    card_skills: list[dict[str, Any]] = [
        {
            # Capacidade principal do agente: é o que o registo pesquisa primeiro.
            "id": cfg.name,
            "name": cfg.name,
            "description": cfg.description,
            "tags": list(cfg.capabilities),
        }
    ]
    for s in skills:
        card_skills.append(
            {
                "id": f"{cfg.name}.{s.name}",
                "name": s.name,
                "description": s.description,
                "tags": list(s.tags),
                "examples": list(s.examples),
            }
        )

    card: dict[str, Any] = {
        "name": cfg.name,
        "description": cfg.description,
        "version": cfg.version,
        "supportedInterfaces": [
            {
                "url": cfg.server.url,
                "protocolBinding": "JSONRPC",
                "protocolVersion": A2A_PROTOCOL_VERSION,
            }
        ],
        "capabilities": {"streaming": True},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": card_skills,
    }
    if org := fornecedor(cfg):
        card["provider"] = {"organization": org, "url": cfg.server.url}
    return card


def fornecedor(cfg: AgentConfig) -> str:
    """Quem fornece o agente, como aparece no cartão (e no Agent Registry): a área.

    O cartão é visível a todos os que veem o registo, por isso não leva o nome nem o
    email do dono: usa a área e, só se não houver área, o dono sem emails.
    """
    texto = cfg.area.strip() or EMAIL.sub("", cfg.owner)
    return re.sub(r"\s+", " ", texto.replace("<>", "").replace("()", "")).strip(" ,;-")


def build_card(cfg: AgentConfig, skills: list[LoadedSkill]) -> AgentCard:
    return parse_agent_card(build_card_dict(cfg, skills))
