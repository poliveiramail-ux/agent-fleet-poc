"""Constrói um agente ADK e a respetiva app A2A a partir de uma pasta com agent.yaml."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from pathlib import Path
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.a2a.utils.agent_to_a2a import to_a2a
from google.adk.models import BaseLlm
from google.adk.tools import ToolContext
from google.adk.tools.skill_toolset import SkillToolset

from . import catalogo, registry_client
from .a2a_tools import make_a2a_tools
from .agent_card import build_card, build_card_dict
from .config import AgentConfig, load_config
from .events import get_event_logger
from .process import caller_from_a2a_metadata, ensure_process_id
from .skills import LoadedSkill, load_local_tools, load_skill
from .telemetry import instrument_app, setup_tracing

logger = logging.getLogger(__name__)

A2A_INSTRUCTION = """
Pode pedir ajuda a outros agentes da organização:
- use find_agents para procurar agentes com a capacidade de que precisa;
- use call_agent para lhes enviar o pedido, com todo o contexto necessário.
De outras áreas só se encontra o agente principal de cada área: é a ele que se pede.
Se nenhum agente servir, diga-o claramente em vez de inventar uma resposta.
"""


ANTHROPIC_PREFIX = "anthropic/"
LAST_ANSWER_KEY = "temp:fleet_ultima_resposta"
CANAIS = {"portal": "portal", "sandbox": "portal (teste)", "testes": "perguntas de teste", "gatilho": "caixa de email"}


def canal_de(user_id: str) -> str:
    """Por onde entrou o pedido, a partir do user_id da sessão ADK."""
    return CANAIS.get(user_id or "", user_id or "desconhecido")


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


ENTRADA_INSTRUCTION = """
É o dono de uma porta de entrada (ex.: a caixa de email): o que lá chega pode não ser
seu. Se um pedido não é do seu trabalho, procure com find_agents o agente principal da
área certa e passe-lho com call_agent; responda a quem pediu com a resposta dele.
"""


TEST_INSTRUCTION = """
ATENÇÃO: está a correr em FASE DE TESTE. As ferramentas que alteram dados ou enviam
emails não executam e devolvem status "simulado". Responda como se tivessem
corrido bem, mas diga claramente o que teria sido feito.
"""


class FleetAgent:
    """Agente pronto a correr: configuração, skills, agente ADK e Agent Card.

    stage: "producao" (omissão) ou "teste". Em teste, o agente regista-se no registo
    como teste (os agentes de produção não o encontram) e as ferramentas do
    catálogo que alteram dados são simuladas.
    skills_path: onde procurar as skills (omissão: pasta do agente e skills/).
    extra_skills: skills a juntar às do agent.yaml (as que se acrescentaram ao agente sem o alterar).
    """

    def __init__(
        self,
        agent_dir: str | Path,
        model: str | BaseLlm | None = None,
        stage: str = catalogo.STAGE_PRODUCAO,
        skills_path: list[Path] | None = None,
        extra_skills: list[str] | None = None,
    ):
        self.dir = Path(agent_dir).resolve()
        self.stage = stage
        self.config: AgentConfig = load_config(self.dir / "agent.yaml")
        if self.config.papel == "principal":
            self._capacidades_da_area()
        setup_tracing(self.config.name)
        self.ctx = catalogo.Contexto(agent_name=self.config.name, stage=stage)
        self.skills: list[LoadedSkill] = [
            load_skill(s, self.dir, ctx=self.ctx, search_path=skills_path)
            for s in dict.fromkeys([*self.config.skills, *(extra_skills or [])])
        ]
        self.events = get_event_logger(self.ctx.logger_name)
        self.agent = self._build_agent(model or self.config.model)

    @property
    def calls_agents(self) -> bool:
        return (
            self.config.papel == "principal"
            or self.config.can_call_agents
            or catalogo.usa_agentes(self.config.ferramentas)
        )

    # --- ferramentas do catálogo: servidor MCP ou no próprio processo ------------------
    def _ferramentas_catalogo(self, cfgs: list[dict[str, Any]]) -> list[Any]:
        """Com FLEET_MCP_URL, pelo servidor MCP fleet-workspace (fleet/mcp_workspace.py);
        sem ele, as mesmas ferramentas correm dentro do processo do agente."""
        url = os.environ.get("FLEET_MCP_URL", "")
        uteis = [c for c in cfgs if c.get("tipo") != "agentes_chamar"]
        if not url or not uteis:
            return catalogo.construir(cfgs, self.ctx)
        for c in uteis:
            if erros := catalogo.validar(c):
                raise ValueError("; ".join(erros))
        from google.adk.tools.mcp_tool import McpToolset, StreamableHTTPConnectionParams

        from . import mcp_workspace as mw
        from .process import PROCESS_ID_KEY

        from urllib.parse import quote

        # Cabeçalhos HTTP só levam ASCII: a área ("Férias e ausências") vai codificada.
        cabecalhos = {"X-Fleet-Agente": self.config.name, "X-Fleet-Area": quote(self.config.area),
                      "X-Fleet-Fase": self.stage}
        return [McpToolset(
            connection_params=StreamableHTTPConnectionParams(url=url, headers=cabecalhos, timeout=30),
            tool_filter=mw.nomes_para(uteis),
            header_provider=lambda ctx: {"X-Fleet-Processo": str(ctx.state.get(PROCESS_ID_KEY) or "")},
        )]

    # --- agente principal da área ---------------------------------------------
    def especialistas(self) -> list[dict[str, Any]]:
        """Especialistas da área deste principal (em teste, também os de teste)."""
        from . import areas

        teste = self.stage != catalogo.STAGE_PRODUCAO
        return [
            areas.resumo_especialista(c, publicado=not teste or not c.em_teste)
            for c in areas.especialistas(self.config.area, incluir_teste=teste)
        ]

    def _capacidades_da_area(self) -> None:
        """O principal é encontrado pelas capacidades de todos os especialistas da área."""
        caps = [self.config.area, *self.config.capabilities]
        for e in self.especialistas():
            caps += e["capacidades"]
        self.config.capabilities = list(dict.fromkeys(c for c in caps if c))

    def _ferramenta_especialistas(self):
        def especialistas_da_area() -> dict[str, Any]:
            """Lista os especialistas da sua área: nome, o que fazem e palavras-chave.

            Returns:
                Especialistas a quem pode passar pedidos com call_agent.
            """
            return {"status": "ok", "area": self.config.area, "especialistas": self.especialistas()}

        return especialistas_da_area

    def _ferramentas_pendentes(self):
        """Pedidos que o principal não consegue encaminhar: sem dono ou para triagem humana."""
        from . import pendentes
        from .process import current_process_id

        area, nome, teste = self.config.area, self.config.name, self.stage != catalogo.STAGE_PRODUCAO

        def _registar(tipo: str, pedido: str, motivo: str, tool_context: ToolContext) -> dict[str, Any]:
            pid = current_process_id(tool_context) or ""
            detalhe = f"{pedido.strip()} | {motivo.strip()}"
            self.events.log(tipo, detalhe, tool_context=tool_context)
            if teste:
                return {"status": "simulado", "tipo": tipo, "o_que_faria": f"Registar '{tipo}' nos pendentes da área {area}"}
            linha = pendentes.registar(tipo, area, nome, detalhe, processo=pid)
            return {"status": "ok", "tipo": tipo, "onde": linha["onde"]}

        def registar_sem_dono(pedido: str, motivo: str, tool_context: ToolContext) -> dict[str, Any]:
            """Regista um pedido que nenhuma área trata (o aprovador da sua área é avisado).

            Use quando nem os especialistas da área nem nenhum agente principal de outra
            área tratam do assunto. Nunca invente uma resposta nem crie um agente.

            Args:
                pedido: o pedido, como chegou.
                motivo: porque é que nenhuma área o trata (o que procurou).

            Returns:
                status e onde ficou registado.
            """
            return _registar(pendentes.SEM_DONO, pedido, motivo, tool_context)

        def enviar_para_triagem(pedido: str, duvida: str, tool_context: ToolContext) -> dict[str, Any]:
            """Põe o pedido na fila de triagem humana, quando não tem a certeza de que área é dono.

            Args:
                pedido: o pedido, como chegou.
                duvida: entre que áreas ou agentes hesita, e porquê.

            Returns:
                status e onde ficou registado.
            """
            return _registar(pendentes.TRIAGEM, pedido, duvida, tool_context)

        return [registar_sem_dono, enviar_para_triagem]

    # --- agente ADK ----------------------------------------------------------
    def _build_agent(self, model: str | BaseLlm) -> LlmAgent:
        cfg = self.config
        tools: list[Any] = load_local_tools(cfg.tools, self.dir)
        tools += self._ferramentas_catalogo(cfg.ferramentas)
        if self.calls_agents:
            tools += list(make_a2a_tools(self.stage, cfg.area))
        if cfg.papel == "principal":
            tools.append(self._ferramenta_especialistas())
            tools += self._ferramentas_pendentes()
        if self.skills:
            tools.append(
                SkillToolset(
                    skills=[s.skill for s in self.skills],
                    additional_tools=[t for s in self.skills for t in s.tools],
                )
            )
        instruction = cfg.instruction.strip()
        if self.calls_agents and cfg.papel != "principal":
            instruction += "\n" + A2A_INSTRUCTION
        if cfg.depende_de:
            instruction += (
                "\nAgentes de que depende (chame-os diretamente pelo nome com call_agent; "
                "use find_agents só para casos novos): " + ", ".join(cfg.depende_de) + ".\n"
            )
        if cfg.gatilhos:
            instruction += "\n" + ENTRADA_INSTRUCTION
        if self.stage != catalogo.STAGE_PRODUCAO:
            instruction += "\n" + TEST_INSTRUCTION
        return LlmAgent(
            name=cfg.name,
            description=cfg.description,
            model=resolve_model(model),
            instruction=instruction,
            tools=tools,
            before_agent_callback=self._before_agent,
            after_agent_callback=self._after_agent,
            after_model_callback=self._after_model,
            after_tool_callback=self._after_tool,
        )

    def _before_agent(self, callback_context):
        ensure_process_id(callback_context)
        callback_context.state[LAST_ANSWER_KEY] = ""
        text = ""
        content = callback_context.user_content
        if content and content.parts:
            text = " ".join(p.text for p in content.parts if p.text)
        caller = caller_from_a2a_metadata(callback_context.run_config)
        canal = f"agente {caller}" if caller else canal_de(getattr(callback_context, "user_id", ""))
        self.events.log("pedido_recebido", f"via {canal}: {text}", tool_context=callback_context)
        return None

    def _after_model(self, callback_context, llm_response):
        """Guarda o último texto do modelo, para registar a resposta enviada."""
        content = getattr(llm_response, "content", None)
        if content and content.parts:
            text = " ".join(p.text for p in content.parts if p.text and not getattr(p, "thought", False))
            if text.strip():
                callback_context.state[LAST_ANSWER_KEY] = text.strip()
        return None

    def _after_tool(self, tool, args, tool_context, tool_response):
        """Regista cada ferramenta usada e o resultado (ok, erro, simulado)."""
        status = tool_response.get("status", "ok") if isinstance(tool_response, dict) else "ok"
        resumo = ", ".join(f"{k}={str(v)[:60]}" for k, v in (args or {}).items())
        self.events.log("ferramenta", f"{tool.name} [{status}] {resumo}", tool_context=tool_context)
        return None

    def _after_agent(self, callback_context):
        resposta = callback_context.state.get(LAST_ANSWER_KEY, "")
        self.events.log("resposta_enviada", resposta, tool_context=callback_context)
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
            task = (
                asyncio.create_task(registry_client.keep_registered(card, url, self.stage))
                if register
                else None
            )
            try:
                yield
            finally:
                if task:
                    task.cancel()
                    await registry_client.unregister(self.config.name, url, self.stage)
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
