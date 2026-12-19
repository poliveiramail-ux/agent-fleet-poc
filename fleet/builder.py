"""Constrói um agente ADK e a respetiva app A2A a partir de uma pasta com agent.yaml."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.a2a.utils.agent_to_a2a import to_a2a
from google.adk.models import BaseLlm
from google.adk.tools.skill_toolset import SkillToolset

from . import registry_client
from .a2a_tools import call_agent, find_agents
from .agent_card import build_card, build_card_dict
from .config import AgentConfig, load_config
from .events import get_event_logger
from .process import ensure_process_id
from .skills import LoadedSkill, load_local_tools, load_skill
from .telemetry import instrument_app, setup_tracing

logger = logging.getLogger(__name__)

A2A_INSTRUCTION = """
Pode pedir ajuda a outros agentes da organização:
- use find_agents para procurar agentes com a capacidade de que precisa;
- use call_agent para lhes enviar o pedido, com todo o contexto necessário.
Se nenhum agente servir, diga-o claramente em vez de inventar uma resposta.
"""


ANTHROPIC_PREFIX = "anthropic/"


def resolve_model(model: str | BaseLlm) -> str | BaseLlm:
    """Traduz o campo model do agent.yaml para o que o ADK espera.

    - "gemini-..."            Gemini pela Agent Platform (Google Cloud)
    - "claude-..."            Claude pelo Model Garden da Agent Platform (Google Cloud)
    - "anthropic/claude-..."  Claude pela API da Anthropic (chave em ANTHROPIC_API_KEY)
    """
    if isinstance(model, str) and model.startswith(ANTHROPIC_PREFIX):
        from google.adk.models.anthropic_llm import AnthropicLlm

        return AnthropicLlm(model=model.removeprefix(ANTHROPIC_PREFIX))
    return model


class FleetAgent:
    """Agente pronto a correr: configuração, skills, agente ADK e Agent Card."""

    def __init__(self, agent_dir: str | Path, model: str | BaseLlm | None = None):
        self.dir = Path(agent_dir).resolve()
        self.config: AgentConfig = load_config(self.dir / "agent.yaml")
        setup_tracing(self.config.name)
        self.skills: list[LoadedSkill] = [load_skill(s, self.dir) for s in self.config.skills]
        self.events = get_event_logger(self.config.name)
        self.agent = self._build_agent(model or self.config.model)

    # --- agente ADK ----------------------------------------------------------
    def _build_agent(self, model: str | BaseLlm) -> LlmAgent:
        cfg = self.config
        tools: list[Any] = load_local_tools(cfg.tools, self.dir)
        if cfg.can_call_agents:
            tools += [find_agents, call_agent]
        if self.skills:
            tools.append(
                SkillToolset(
                    skills=[s.skill for s in self.skills],
                    additional_tools=[t for s in self.skills for t in s.tools],
                )
            )
        instruction = cfg.instruction.strip()
        if cfg.can_call_agents:
            instruction += "\n" + A2A_INSTRUCTION
        return LlmAgent(
            name=cfg.name,
            description=cfg.description,
            model=resolve_model(model),
            instruction=instruction,
            tools=tools,
            before_agent_callback=self._before_agent,
            after_agent_callback=self._after_agent,
        )

    def _before_agent(self, callback_context):
        ensure_process_id(callback_context)
        text = ""
        content = callback_context.user_content
        if content and content.parts:
            text = " ".join(p.text for p in content.parts if p.text)
        self.events.log("pedido_recebido", text, tool_context=callback_context)
        return None

    def _after_agent(self, callback_context):
        self.events.log("resposta_enviada", tool_context=callback_context)
        return None

    # --- Agent Card e app A2A ------------------------------------------------
    @property
    def card_dict(self) -> dict[str, Any]:
        return build_card_dict(self.config, self.skills)

    def a2a_app(self, register: bool = True):
        """App ASGI que serve o agente por A2A e se regista no arranque."""
        card = self.card_dict

        @contextlib.asynccontextmanager
        async def lifespan(_app):
            url = registry_client.registry_url()
            task = asyncio.create_task(registry_client.keep_registered(card, url)) if register else None
            try:
                yield
            finally:
                if task:
                    task.cancel()
                    await registry_client.unregister(self.config.name, url)
                self.events.flush()

        app = to_a2a(
            self.agent,
            agent_card=build_card(self.config, self.skills),
            lifespan=lifespan,
        )
        return instrument_app(app)


def run(agent_dir: str | Path) -> None:
    """Arranca o agente localmente (uvicorn) no host/porta de agent.yaml."""
    import uvicorn

    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # o heartbeat faria muito ruído
    fleet_agent = FleetAgent(agent_dir)
    server = fleet_agent.config.server
    uvicorn.run(fleet_agent.a2a_app(), host=server.host, port=server.port)
