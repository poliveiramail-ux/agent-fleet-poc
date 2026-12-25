"""Gera o Agent Card A2A de um agente a partir do agent.yaml e das skills incluídas."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from a2a.client.card_resolver import parse_agent_card
from a2a.types import AgentCard

from . import acesso, chave
from .config import AgentConfig
from .process import EXTENSAO
from .skills import LoadedSkill

A2A_PROTOCOL_VERSION = "1.0"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
# Etiquetas no cartão (e no Agent Registry): o agente principal de uma área, e os
# especialistas, que só se encontram dentro da sua área (fleet/areas.py).
TAG_PRINCIPAL = "fleet-principal"
TAG_INTERNO = "fleet-interno"
# O agente que recebe uma caixa de email: distribui pedidos, por isso nenhum agente lhe passa um.
TAG_RECECAO = "fleet-rececao"
# Numa skill do cartão de um principal: é um processo em produção da área.
TAG_PROCESSO = "fleet-processo"


def area_do_cartao(card: dict[str, Any]) -> str:
    """Área de um agente, pelo cartão: o fornecedor (provider.organization)."""
    return str((card.get("provider") or {}).get("organization", ""))


def _tags(card: dict[str, Any]) -> list[str]:
    skills = card.get("skills") or []
    return list(skills[0].get("tags") or []) if skills else []


def e_principal(card: dict[str, Any]) -> bool:
    return TAG_PRINCIPAL in _tags(card)


def e_interno(card: dict[str, Any]) -> bool:
    """Especialista de uma área: fora dela só se chega pelo agente principal."""
    return TAG_INTERNO in _tags(card)


def e_rececao(card: dict[str, Any]) -> bool:
    return TAG_RECECAO in _tags(card)


def apresentacao(card: dict[str, Any]) -> list[str]:
    """O que o cartão diz que o agente faz, para comparar com um pedido: descrição, etiquetas e skills.

    O nome do agente não entra (nem como id ou nome da primeira skill, que é o próprio agente):
    um agente é encontrado pelo que faz.
    """
    partes = [str(card.get("description", ""))]
    for s in card.get("skills") or []:
        if s.get("name") != card.get("name"):
            partes.append(str(s.get("name", "")))
        partes += [str(s.get("description", "")), *map(str, s.get("examples") or [])]
        partes += [str(t) for t in s.get("tags") or [] if t not in (TAG_PRINCIPAL, TAG_INTERNO, TAG_RECECAO, TAG_PROCESSO)]
    return partes


def etiquetas_de_papel(cfg: AgentConfig) -> list[str]:
    if cfg.papel == "principal":
        return [TAG_PRINCIPAL]
    if cfg.papel == "rececao":
        return [TAG_RECECAO]
    return [TAG_INTERNO] if cfg.area.strip() else []


def build_card_dict(cfg: AgentConfig, skills: list[LoadedSkill]) -> dict[str, Any]:
    """Agent Card em JSON (formato A2A 1.0), pronto a enviar para o registo."""
    # A exceção de mostrar os dados da equipa vê-se no cartão: é por ele que outro agente sabe a quem pedir.
    descricao = f"{cfg.description.strip()} {acesso.NO_CARTAO}" if cfg.dados_de_outros == acesso.EQUIPA else cfg.description
    card_skills: list[dict[str, Any]] = [
        {
            # Capacidade principal do agente: é o que o registo pesquisa primeiro.
            "id": cfg.name,
            "name": cfg.name,
            "description": descricao,
            "tags": (list(cfg.capabilities) + etiquetas_de_papel(cfg)) or [cfg.name],
            **({"examples": list(cfg.exemplos)} if cfg.exemplos else {}),
        }
    ]
    for s in skills:
        card_skills.append(
            {
                "id": f"{cfg.name}.{s.name}",
                "name": s.name,
                "description": s.description,
                "tags": list(s.tags) or [s.name],  # o Agent Registry recusa um cartão com uma skill sem etiquetas
                "examples": list(s.examples),
            }
        )
    for p in cfg.processos:
        card_skills.append({"id": f"{cfg.name}.{p['nome']}", "name": p["titulo"], "tags": [TAG_PROCESSO],
                            "description": f"Process that can be started here: {p['descricao'] or p['titulo']}"})

    card: dict[str, Any] = {
        "name": cfg.name,
        "description": descricao,
        "version": versao(cfg, skills),
        "supportedInterfaces": [
            {
                "url": cfg.server.url,
                "protocolBinding": "JSONRPC",
                "protocolVersion": A2A_PROTOCOL_VERSION,
            }
        ],
        "capabilities": {"streaming": True, "extensions": [{
            "uri": EXTENSAO,  # sem "required": quem não a conhece também pode pedir
            "description": "Who is asking, the process a request belongs to and the language to answer in",
        }]},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": card_skills,
        **chave.no_cartao(),
    }
    if org := fornecedor(cfg):
        card["provider"] = {"organization": org, "url": cfg.server.url}
    return card


def versao(cfg: AgentConfig, skills: list[LoadedSkill]) -> str:
    """A versão do agente e um código que muda quando ele muda: no que o cartão diz, nas instruções ou nas skills.

    Fica de fora o que não muda o que o agente faz: onde corre, de quem é e as perguntas de teste."""
    fora = {"server", "owner", "aprovador", "testes", "depende_de"} | (set() if cfg.dados_de_outros else {"dados_de_outros"})
    base = [cfg.model_dump(mode="json", exclude=fora),
            [[s.name, s.description, s.tags, s.examples, s.skill.instructions] for s in skills]]
    codigo = hashlib.sha256(json.dumps(base, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:8]
    return f"{cfg.version}+{codigo}"


def fornecedor(cfg: AgentConfig) -> str:
    """Quem fornece o agente, como aparece no cartão (e no Agent Registry): a área.

    O cartão é visível a todos os que veem o registo, por isso não leva o nome nem o
    email do dono: usa a área e, só se não houver área, o dono sem emails.
    """
    texto = cfg.area.strip() or EMAIL.sub("", cfg.owner)
    return re.sub(r"\s+", " ", texto.replace("<>", "").replace("()", "")).strip(" ,;-")


def build_card(cfg: AgentConfig, skills: list[LoadedSkill]) -> AgentCard:
    return parse_agent_card(build_card_dict(cfg, skills))
