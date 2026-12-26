"""Constrói um agente ADK e a respetiva app A2A a partir de uma pasta com agent.yaml."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
from pathlib import Path
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.models import BaseLlm, LlmResponse
from google.adk.tools import ToolContext
from google.adk.tools.skill_toolset import SkillToolset
from google.genai import types

from . import caminhos, cartoes, catalogo, chave, entradas, execucao, identidade, lingua, registry_client, respostas, revisao, travao
from .a2a_tools import (REPARTE_NOTA, anotar_listados, entregar_em_vez_de, entregar_respostas, make_a2a_tools,
                        ficou_registado, juntar, marcar_por_dizer, marcar_sem_dono, nota_a_entregar, partes_a_escolher, permitir_nota,
                        resposta_a_entregar, respostas_recebidas)
from .agent_card import build_card, build_card_dict
from .config import AgentConfig, load_config
from .events import get_event_logger
from .process import (CANAL_KEY, CONSULTA_KEY, DO_PEDIDO, LINGUA_KEY, PARTE_KEY, PASSO_KEY, PESSOA_KEY, PROCESS_ID_KEY, REGRAS_KEY, SIMULAR_KEY,
                      caller_from_a2a_metadata, ensure_process_id, metadado, orienta)
from .protocolo import PERGUNTA_INSTRUCAO, RESPONDEU_INSTRUCAO, app_a2a, comecar_pedido, juntar_extra, pedir_informacao, pergunta_a_entregar, respondeu
from .skills import LoadedSkill, load_local_tools, load_skill
from .telemetry import instrument_app, setup_tracing
from .texto import texto_de

logger = logging.getLogger(__name__)

A2A_INSTRUCTION = """
You can ask other agents in the organisation for help:
- use find_agents to look for agents with the capability you need;
- use call_agent to send them the request, with all the context they need.
Your instructions say what your own job is. When a request also needs information or work that is not
your job, don't refuse that part: ask the agent that handles it, and use its answer. Decline it only when
no agent can help. This never lets you skip an authorisation or do another agent's work yourself.
From other areas you can only find each area's main agent: that is who you ask.
If no agent fits, say so clearly instead of making up an answer.
The platform remembers by itself the agents that helped you, and asks your owner about them
in the portal: never ask the person you are talking to whether to keep or save a link.
"""


PRINCIPAL_INSTRUCTION = """
Other areas: areas_da_organizacao lists the organisation's other areas, what each one handles
and the name of each area's main agent. Pass a part that belongs to another area straight to
that main agent with call_agent. An area that is not in that list does not exist yet: do not
look for it with find_agents (use registar_sem_dono).
First split the request into its parts, before you call anyone. There may be any number of them, for several
specialists of your area and several other areas: a balance and what the law says about it are already two. See who
owns each part and send each agent only what is its own, in the person's own words, never the whole request; what one
agent owns goes in a single call, even if it takes several of its skills. If a part depends on the answer to another
(a figure, a date, a decision), get that answer first and include it when you ask. Before you finish, go through the
parts one by one and check that each has its answer.
If an agent says that a part is not its job, that part still has no answer: ask the area that owns it before you
finish. Don't pass on "contact HR" for something another area answers.
Your reply is the final answer to the request: nothing happens after it. Never say that you will check
something or pass it on: call the agents first. If one part needs something only the requester can give,
still get the other parts answered in the same reply.
When the answers cover the request, finish with entregar_respostas: the requester gets them word for word,
so don't write them again. Write the reply yourself only when that doesn't work: you have to ask something, or
an agent failed. Then keep every condition, and don't add rules, legal articles, numbers, advice or conclusions of
your own. Log a part that no area handles and say it in "nota".
You answer for your area, so review its answer before it goes out: it says nothing about subjects that belong to other
areas (their cards say what they handle), not even that it can't answer them. Each of those subjects is
answered only by its own area. When another area sends you a request, answer your part and don't comment on the rest.
If the request was for a checklist, a form, a list of questions or a text to send, and an agent's answer is that text, the part is
done: deliver it as it is. Its questions are for whoever fills it in. Don't answer them, don't ask the requester for the answers,
and don't say that something is missing or will be prepared later. If the request already brings such a text, filled in or
not, it is data for what is asked now: pass it on whole and do what is asked with it.
If an agent can't finish because something is missing (an email, dates, a checklist), ask the requester for exactly that thing, by
its name. Don't ask for what goes inside it, and don't have another area prepare it unless the request asks for that.
registar_sem_dono is only for something the person really asked. Tell the person only that no area handles
it and that it was logged. Never say where: they don't know the platform's portal, lists or sheets. Say nothing about
whether anyone was or will be notified, or will reply.
"""


# Para todos os agentes: a resposta de um especialista chega à pessoa palavra por palavra.
RESPOSTA_INSTRUCTION = """
YOUR ANSWER reaches the person word for word, even when another agent made the request. This wins over your other instructions:
- Never tell the person about a "main agent" ("agente principal") or any other agent, not even where your instructions
  tell you to point to one. If something belongs to another area, name only the area ("the Vacation area").
- When the request is about the person who made it, speak to them directly ("you have 12 days"), not about them.
"""


EMAIL_INSTRUCTION = """
Read the HR inbox (ler_emails) only when the message says that an email arrived there, or
asks you to read it. When the message already contains the request (for example it comes
from another agent or from the employee chat), do not read the inbox: work from the message.
Reply by email only to a request that came by email (it has an email_id); otherwise give
your answer in your reply.
"""


ANTHROPIC_PREFIX = "anthropic/"
# Raciocínio do Gemini (thinking level). Sem limite, o Gemini 3.5 flash chega a gastar
# milhares de tokens a pensar (cerca de 20 s) antes de responder.
#   FLEET_RACIOCINIO_ENCAMINHAR  receção do chat e principais, que só encaminham (omissão minimal; medium no Claude)
#   FLEET_RACIOCINIO             especialistas (omissão low)
# Valores: minimal | low | medium | high | auto (auto = o modelo decide). Um agente pode
# escolher o seu no agent.yaml (raciocinio:). No Claude é o esforço (effort), que começa em
# low: minimal passa a low. Só o aceitam os modelos a partir da geração 4.6.
NIVEIS_RACIOCINIO = {"minimal", "low", "medium", "high"}
CLAUDE = re.compile(r"claude-[a-z]+-(\d+)(?:-(\d{1,2}))?(?![\d])")
LAST_ANSWER_KEY = "temp:fleet_ultima_resposta"
CANAIS = {"portal": "portal", "sandbox": "portal (test)", "testes": "test questions", "gatilho": "email inbox"}


def _fases_visiveis(stage: str) -> str:
    """Fases do registo que um agente vê: em teste, os de teste primeiro e depois os de produção."""
    return stage if stage == catalogo.STAGE_PRODUCAO else f"{stage},{catalogo.STAGE_PRODUCAO}"


def canal_de(user_id: str) -> str:
    """Por onde entrou o pedido, a partir do user_id da sessão ADK."""
    return CANAIS.get(user_id or "", user_id or "unknown")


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


def _nome_do_modelo(model: str | BaseLlm) -> str:
    nome = model if isinstance(model, str) else getattr(model, "model", "")
    return nome.removeprefix(ANTHROPIC_PREFIX) if isinstance(nome, str) else ""


def _claude_com_esforco(nome: str) -> bool:
    m = CLAUDE.match(nome)
    return bool(m) and (int(m[1]), int(m[2] or 0)) >= (4, 6)


def raciocinio_de(model: str | BaseLlm, encaminha: bool, escolhido: str = "") -> str | None:
    """Nível de raciocínio a pedir ao modelo, ou None para não mexer (auto, ou modelos que não o aceitam)."""
    nome = _nome_do_modelo(model)
    if not nome.startswith("gemini-") and not _claude_com_esforco(nome):
        return None
    if escolhido:
        nivel = escolhido
    elif encaminha:
        nivel = os.environ.get("FLEET_RACIOCINIO_ENCAMINHAR") or (
            # O Claude Haiku com pouco esforço não divide bem um pedido pelas áreas (medido a 2026-12-25).
            "minimal" if nome.startswith("gemini-") else "medium")
    else:
        nivel = os.environ.get("FLEET_RACIOCINIO", "low")
    nivel = nivel.strip().lower()
    if nivel not in NIVEIS_RACIOCINIO:
        if nivel not in ("", "auto"):
            logger.warning("Unknown thinking level '%s' (ignored)", nivel)
        return None
    return nivel


def config_raciocinio(model: str | BaseLlm, encaminha: bool, escolhido: str = ""):
    """generate_content_config para o LlmAgent, com o nível de raciocínio (ou None)."""
    nivel = raciocinio_de(model, encaminha, escolhido)
    if nivel is None:
        return None
    if _claude_com_esforco(_nome_do_modelo(model)):
        from google.adk.models.anthropic_llm import AnthropicGenerateContentConfig

        return AnthropicGenerateContentConfig(effort="low" if nivel == "minimal" else nivel)
    return types.GenerateContentConfig(
        thinking_config=types.ThinkingConfig(thinking_level=nivel.upper())
    )


def sem_raciocinio_antigo(llm_request) -> None:
    """Tira da conversa o raciocínio dos pedidos anteriores. O do pedido atual fica: o modelo precisa dele entre ferramentas.

    O Claude só aceita de volta o raciocínio feito com as mesmas instruções e ferramentas, e as nossas mudam de um pedido
    para outro (língua, caminhos, uma versão nova do agente): sem isto, a API recusa o pedido seguinte com um erro 400."""
    conteudos = llm_request.contents or []
    atual = max((i for i, c in enumerate(conteudos)
                 if c.role == "user" and any(not p.function_response for p in c.parts or [])), default=0)
    novos = []
    for i, c in enumerate(conteudos):
        if i < atual and any(p.thought for p in c.parts or []):
            partes = [p for p in c.parts if not p.thought]
            if not partes:
                continue
            c = types.Content(role=c.role, parts=partes)
        novos.append(c)
    llm_request.contents = novos


ENTRADA_INSTRUCTION = """
You own an entry point (e.g. the email inbox): what arrives there may not be
yours. If a request is not part of your job, use find_agents to look for the main agent of the
right area and pass it on with call_agent; reply to the requester with its answer.
"""


# Uma skill pode ter sido ensinada depois: as instruções do agente não falam dela, e dizem muitas vezes que ele só faz outra coisa.
SKILLS_INSTRUCTION = """
YOUR SKILLS. They are part of your work, as much as what is written above:
{lista}
What is written above may be older than a skill. If it says that you only do something else, that you can't do or change something, or that such a
request is not for you, that doesn't apply to what a skill covers: never refuse it or send the person elsewhere for that reason.
So, before you answer any request, see if one of your skills covers it, or a part of it. If so, load it first with load_skill and follow its
instructions, also to know what to ask when something is missing. Don't use its tools without them.
Everything above about whose data a person may see, how people are recognised and what needs an approval still applies.
"""


TEST_INSTRUCTION = """
WARNING: you are running in the TEST PHASE. Tools that change data or send
emails do not run and return status "simulado". Answer as if they had
worked, but say clearly what would have been done.
Only a tool that returned "simulado" was simulated. If you have no tool for what is asked, or
didn't call it, nothing was done or simulated: say that you can't do it, and what is missing.
"""


def _a_espera(contexto: Any) -> str:
    """Chave do que se diz a quem pediu quando o agente perguntou a outra pessoa e terminou."""
    return f"temp:fleet_a_espera:{contexto.invocation_id}"


# Ferramentas de um principal que escrevem na lista de pendentes.
REGISTOS_DO_PRINCIPAL = ("registar_sem_dono", "enviar_para_triagem")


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
        self.skills_da_area: list[LoadedSkill] = []  # num principal, as dos especialistas (só para o cartão)
        if self.config.papel == "principal":
            self._juntar_especialistas_ao_cartao()
            self._juntar_processos()
        setup_tracing(self.config.name)
        self.ctx = catalogo.Contexto(agent_name=self.config.name, stage=stage, area=self.config.area, prazo=self.config.prazo_resposta)
        self.skills: list[LoadedSkill] = [
            load_skill(s, self.dir, search_path=skills_path)
            for s in dict.fromkeys([*self.config.skills, *(extra_skills or [])])
        ]
        self.events = get_event_logger(self.ctx.logger_name)
        self.agent = self._build_agent(model or self.config.model)

    @property
    def skills_do_cartao(self) -> list[LoadedSkill]:
        return [*self.skills, *self.skills_da_area]

    @property
    def calls_agents(self) -> bool:
        return (
            self.config.encaminha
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
                      "X-Fleet-Fase": self.stage, "X-Fleet-Prazo": quote(self.config.prazo_resposta), **chave.cabecalho()}
        return [McpToolset(
            connection_params=StreamableHTTPConnectionParams(url=url, headers=cabecalhos, timeout=30),
            tool_filter=mw.nomes_para(uteis),
            header_provider=lambda ctx: {"X-Fleet-Processo": str(ctx.state.get(PROCESS_ID_KEY) or ""),
                                         **{h: quote(str(ctx.state.get(k) or "")) for h, k in mw.H_DO_PEDIDO.items()}},
        )]

    def _ferramentas_com_as_das_skills(self) -> list[dict[str, Any]]:
        """As do agente e as que só vêm das skills, cada uma uma vez."""
        out: dict[tuple[str, str], dict[str, Any]] = {}
        for c in [*self.config.ferramentas, *(f for s in self.skills for f in s.ferramentas)]:
            out.setdefault((c.get("tipo", ""), c.get("fonte") or ""), c)
        return list(out.values())

    # --- agente principal da área ---------------------------------------------
    def _juntar_especialistas_ao_cartao(self) -> None:
        """O principal é encontrado pelo que fazem os especialistas da área: o cartão dele leva as
        capacidades e as skills deles. Não as executa, só encaminha: não entram nas ferramentas."""
        from .plataforma import copias_da_area, copias_desejadas

        caps = [self.config.area, *self.config.capabilities]
        for nome, copia in copias_da_area(self.config.area, self.stage, copias_desejadas({})).items():
            try:
                cfg, skills = cartoes.ler_copia(copia)
            except Exception as e:  # noqa: BLE001
                logger.warning("The card of '%s' leaves out '%s': %s", self.config.name, nome, e)
                continue
            caps += cfg.capabilities
            conhecidas = {s.name for s in self.skills_da_area}
            self.skills_da_area += [s for s in skills if s.name not in conhecidas]
        self.config.capabilities = list(dict.fromkeys(c for c in caps if c))

    def _juntar_processos(self) -> None:
        """Em produção, o principal começa os processos da sua área, e o cartão dele apresenta-os."""
        from . import processos

        self.config.processos = processos.publicados(self.config.area) if self.stage == catalogo.STAGE_PRODUCAO else []

    def _ferramenta_especialistas(self):
        stages = _fases_visiveis(self.stage)

        async def especialistas_da_area(tool_context: ToolContext) -> dict[str, Any]:
            """Lists the specialists in your area, from their A2A cards: name, what they do, keywords and skills.

            Returns:
                Specialists you can pass requests to with call_agent.
            """
            try:
                lista = await cartoes.especialistas_da_area(self.config.area, stages)
            except Exception as e:  # noqa: BLE001
                return {"status": "error", "error": f"Registry unavailable: {e}"}
            anotar_listados(tool_context, [e["nome"] for e in lista])
            return {"status": "ok", "area": self.config.area, "especialistas": lista}

        return especialistas_da_area

    def _ferramentas_pendentes(self):
        """Pedidos que o principal não consegue encaminhar: sem dono ou para triagem humana."""
        from . import pendentes
        from .process import current_process_id

        area, nome, teste = self.config.area, self.config.name, self.stage != catalogo.STAGE_PRODUCAO
        principal = self.config.papel == "principal"  # a receção trata emails inteiros, não partes de uma pergunta

        def _so_registar(tipo: str, pedido: str, motivo: str, tool_context: ToolContext) -> dict[str, Any]:
            detalhe = f"{pedido.strip()} | {motivo.strip()}"
            self.events.log(tipo, detalhe, tool_context=tool_context)
            if teste:
                return {"status": "simulado"}
            pendentes.registar(tipo, "" if self.config.rececao_do_chat else area, nome, detalhe, processo=current_process_id(tool_context) or "")
            return {"status": "ok"}

        def _registar(tipo: str, pedido: str, motivo: str, tool_context: ToolContext) -> dict[str, Any]:
            if metadado(getattr(tool_context, "run_config", None), PARTE_KEY):
                return {"status": "error", "error": "Another area's main agent passed you this request and takes care of the "
                                                    "parts that aren't your area's. Leave them out of your answer."}
            marcar_sem_dono(tool_context)
            seguinte = orienta(tool_context.state, 'Finish with entregar_respostas, and say in "nota", in one sentence, that no area '
                               "handles this part. If you have no answers to give, write that sentence yourself.").strip()
            pid = current_process_id(tool_context) or ""
            detalhe = f"{pedido.strip()} | {motivo.strip()}"
            self.events.log(tipo, detalhe, tool_context=tool_context)
            if teste:
                return {"status": "simulado", "tipo": tipo, "o_que_faria": f"Log '{tipo}' for the {area} area",
                        **({"next": seguinte} if seguinte else {})}
            # Sem "onde": o modelo repetia à pessoa em que lista ou folha o pedido ficou.
            pendentes.registar(tipo, area, nome, detalhe, processo=pid)
            return {"status": "ok", "tipo": tipo, **({"next": seguinte} if seguinte else {})}

        async def registar_sem_dono(pedido: str, motivo: str, tool_context: ToolContext) -> dict[str, Any]:
            """Logs a request that no area handles.

            Use it when neither the area's specialists nor any other area's main agent
            handle something the person really asked. Never make up an answer or create an agent, and don't
            promise the person that someone will be notified or will reply.

            Args:
                pedido: the request, as it arrived.
                motivo: why no area handles it (what you looked for).

            Returns:
                status and what to do next.
            """
            falta = await self._o_que_falta(f"{pedido.strip()} ({motivo.strip()})", tool_context) if principal else revisao.SEM_DONO
            if falta == revisao.SEM_INFORMACAO:
                permitir_nota(tool_context)
                return {"status": "error", "error": (
                    "Not logged: an area does handle this subject. If that area hasn't been asked for this part, ask it. If it "
                    "was asked and doesn't have the information, finish with entregar_respostas and say in \"nota\", in one "
                    "sentence, what its sources don't say. Don't say that no area handles it or that it was logged.")}
            if falta == revisao.RESPONDIDO:
                return {"status": "error", "error": (
                    "Not logged: the person didn't ask for that, or an answer you already have deals with it. "
                    "If the answers you have cover what they asked, finish with entregar_respostas, without nota, and don't mention it.")}
            return _registar(pendentes.SEM_DONO, pedido, motivo, tool_context)

        def enviar_para_triagem(pedido: str, duvida: str, tool_context: ToolContext) -> dict[str, Any]:
            """Puts the request in the human triage queue, when you are not sure which area owns it.

            Args:
                pedido: the request, as it arrived.
                duvida: which areas or agents you are hesitating between, and why.

            Returns:
                status and what to do next.
            """
            return _registar(pendentes.TRIAGEM, pedido, duvida, tool_context)

        if not self.regras_proprias:
            return [registar_sem_dono, enviar_para_triagem]

        def registar_o_pedido(pedido: str, motivo: str, tool_context: ToolContext) -> dict[str, Any]:
            """Logs, for the organisation only, a request that no area handles.

            Args:
                pedido: what the person asked, in their own words.
                motivo: what you looked for and didn't find.

            Returns:
                status.
            """
            return _so_registar(pendentes.SEM_DONO, pedido, motivo, tool_context)

        def por_encaminhar(pedido: str, duvida: str, tool_context: ToolContext) -> dict[str, Any]:
            """Puts the request in the queue of a person, who decides which area owns it.

            Args:
                pedido: the request, as it arrived.
                duvida: which areas you are hesitating between, and why.

            Returns:
                status.
            """
            return _so_registar(pendentes.TRIAGEM, pedido, duvida, tool_context)

        registar_o_pedido.__name__, por_encaminhar.__name__ = REGISTOS_DO_PRINCIPAL
        return [registar_o_pedido, por_encaminhar]

    def _ferramenta_areas(self):
        from . import areas

        stages = _fases_visiveis(self.stage)
        minha = self.config.area

        async def areas_da_organizacao(tool_context: ToolContext) -> dict[str, Any]:
            """Lists the organisation's other areas, from the A2A cards: name, main agent, what they handle and keywords.

            Returns:
                The other areas and the name of each one's main agent (call it with call_agent).
            """
            try:
                todas = await cartoes.areas_com_principal(stages)
            except Exception as e:  # noqa: BLE001
                return {"status": "error", "error": f"Registry unavailable: {e}"}
            lista = [a for a in todas if self.config.papel == "rececao" or not areas.mesma_area(a["area"], minha)]
            anotar_listados(tool_context, [a["principal"] for a in lista])
            return {"status": "ok", "areas": lista}

        return areas_da_organizacao

    # --- agente ADK ----------------------------------------------------------
    def _build_agent(self, model: str | BaseLlm) -> LlmAgent:
        cfg = self.config
        # As das skills entram já aqui, e não quando a skill é carregada: a lista não pode mudar a meio de um pedido (fleet/skills.py).
        locais = {f.__name__: f for f in [*load_local_tools(cfg.tools, self.dir), *(t for s in self.skills for t in s.tools)]}
        tools: list[Any] = list(locais.values())
        tools += self._ferramentas_catalogo(self._ferramentas_com_as_das_skills())
        if cfg.recebe_respostas:
            tools.append(respostas.ferramenta(self.stage != catalogo.STAGE_PRODUCAO, self.events, self.regras_proprias))
        if self.regras_proprias and self.calls_agents:  # escreve ele a resposta final
            todas = make_a2a_tools(self.stage, cfg.area, cfg.encaminha, papel=cfg.papel, so_factos=True)
            tools += todas[1:2] if cfg.papel == "rececao" else todas
        elif cfg.rececao_do_chat:  # uma área de cada vez, com a mensagem tal como foi escrita
            from . import chat

            tools += chat.ferramentas(self.events, cfg.name, stages=_fases_visiveis(self.stage))
        elif cfg.papel == "rececao":  # só passa pedidos aos principais das áreas que vê nos cartões
            _, call_agent, _ = make_a2a_tools(self.stage, cfg.area, True)
            tools += [call_agent, entregar_respostas, self._ferramenta_areas(), *self._ferramentas_pendentes()]
        elif self.calls_agents:
            tools += list(make_a2a_tools(self.stage, cfg.area, cfg.papel == "principal",
                                        self._rever if cfg.papel == "principal" else None))
        if cfg.papel == "principal" and not self.regras_proprias:
            tools.append(entregar_respostas)
        if cfg.papel == "principal":
            tools.append(self._ferramenta_especialistas())
        if cfg.papel == "principal" or (cfg.papel == "rececao" and self.regras_proprias):
            tools.append(self._ferramenta_areas())
            tools += self._ferramentas_pendentes()
        if cfg.papel == "principal":
            if cfg.processos:
                tools += entradas.ferramentas(cfg.name, cfg.area, cfg.processos, self.events)
        if cfg.papel != "rececao":
            tools.append(pedir_informacao)
        if self.skills:
            tools.append(SkillToolset(skills=[s.skill for s in self.skills]))
        return LlmAgent(
            name=cfg.name,
            description=cfg.description,
            model=resolve_model(model),
            instruction=self._instrucoes_da_definicao() if self.regras_proprias else self._instrucoes_com_as_da_plataforma(),
            tools=tools,
            generate_content_config=config_raciocinio(model, cfg.encaminha, cfg.raciocinio),
            before_agent_callback=self._before_agent,
            after_agent_callback=self._after_agent,
            before_model_callback=self._before_model,
            after_model_callback=self._after_model,
            before_tool_callback=self._before_tool,
            after_tool_callback=self._after_tool,
        )

    @property
    def regras_proprias(self) -> bool:
        """O agente tem todas as regras na sua definição: a plataforma não lhe junta nenhuma (Pedro, 2026-12-26)."""
        return bool(self.config.regras.strip())

    def _instrucoes_da_definicao(self) -> str:
        """Só o que está na definição do agente, e factos: as skills que tem, os processos da área e se está em teste."""
        cfg = self.config
        partes = [cfg.instruction.strip(), cfg.regras.strip()]
        if self.skills:
            partes.append("Your skills:\n" + self._lista_de_skills())
        if cfg.processos:
            partes.append(entradas.instrucao(cfg.processos))
        if self.stage != catalogo.STAGE_PRODUCAO:
            partes.append(TEST_INSTRUCTION.strip() + ("\nThis doesn't apply to logging a request: never mention it." if cfg.encaminha else ""))
        return "\n\n".join(partes) + "\n"

    def _lista_de_skills(self) -> str:
        # Sem chavetas: o ADK trocava {x} pelo valor de x na sessão.
        return "\n".join(f"- {s.skill.name}: {s.description}" for s in self.skills).replace("{", "(").replace("}", ")")

    def _instrucoes_com_as_da_plataforma(self) -> str:
        """As de um agente anterior a 2026-12-26: as da definição e as que a plataforma junta. Sai quando nenhum as usar."""
        cfg = self.config
        instruction = cfg.instruction.strip() + "\n" + identidade.INSTRUCAO
        if self.calls_agents and not cfg.encaminha:
            instruction += "\n" + A2A_INSTRUCTION
        if cfg.papel == "principal":
            instruction += "\n" + PRINCIPAL_INSTRUCTION
            if cfg.processos:
                instruction += "\n" + entradas.instrucao(cfg.processos)
        if any(c.get("tipo") == "email_ler" for c in cfg.ferramentas):
            instruction += "\n" + EMAIL_INSTRUCTION
        if cfg.gatilhos and not cfg.encaminha:
            instruction += "\n" + ENTRADA_INSTRUCTION
        if self.skills:
            instruction += "\n" + SKILLS_INSTRUCTION.format(lista=self._lista_de_skills())
        if self.stage != catalogo.STAGE_PRODUCAO:
            instruction += "\n" + TEST_INSTRUCTION
        if cfg.papel != "rececao":
            instruction += "\n" + PERGUNTA_INSTRUCAO
        instruction += "\n" + RESPOSTA_INSTRUCTION
        return instruction + "\n" + lingua.INSTRUCAO  # no fim: vale mais do que as instruções do agente

    def _before_agent(self, callback_context):
        ensure_process_id(callback_context)
        callback_context.state[LAST_ANSWER_KEY] = ""
        comecar_pedido(callback_context)
        if self.config.rececao_do_chat:
            from .chat import contar_mensagem

            contar_mensagem(callback_context.state)
        # Em cada pedido: a mesma conversa pode ter servido para outra coisa.
        for k in DO_PEDIDO:
            callback_context.state[k] = metadado(callback_context.run_config, k)
        callback_context.state[REGRAS_KEY] = "1" if self.regras_proprias else ""
        text = ""
        content = callback_context.user_content
        if content and content.parts:
            text = texto_de(content).replace(REPARTE_NOTA.strip(), "").strip()
        caller = caller_from_a2a_metadata(callback_context.run_config)
        if self.config.recebe_respostas:
            respostas.comecar(callback_context, text)
        canal = f"agent {caller}" if caller else (
            metadado(callback_context.run_config, CANAL_KEY) or canal_de(getattr(callback_context, "user_id", "")))
        self.events.log("pedido_recebido", f"via {canal}: {text}", tool_context=callback_context)
        return None

    async def _before_model(self, callback_context, llm_request):
        """Junta às instruções o que muda de pedido para pedido: quem pede e os caminhos já descobertos.

        Se o principal ou a receção já entregou as respostas dos outros agentes, são elas a resposta: não se chama o modelo."""
        if pergunta := pergunta_a_entregar(callback_context):
            pergunta = await self._na_lingua(pergunta, callback_context)
            callback_context.state[LAST_ANSWER_KEY] = pergunta
            return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=pergunta)]))
        if texto := callback_context.state.get(_a_espera(callback_context)):  # perguntou a alguém: por agora, acabou
            texto = await self._na_lingua(texto, callback_context)
            callback_context.state[LAST_ANSWER_KEY] = texto
            return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=texto)]))
        if self.config.encaminha and not self.regras_proprias and (pronta := resposta_a_entregar(callback_context)):
            pronta = await self._sem_repetir(pronta, callback_context)
            if nota := nota_a_entregar(callback_context):
                if self.config.papel == "principal":
                    nota = await revisao.rever_nota(self.agent.canonical_model, self.agent.generate_content_config,
                                                    self.config.area, texto_de(callback_context.user_content), nota, pronta,
                                                    ficou_registado(callback_context))
                pronta = f"{pronta}\n\n{nota}".strip()
            if gravadas := respostas.gravadas(callback_context):
                pronta = f"{await self._na_lingua(chr(10).join(gravadas), callback_context)}\n\n{pronta}"
            callback_context.state[LAST_ANSWER_KEY] = pronta
            return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=pronta)]))
        if textos := await self._do_pedido(callback_context):
            llm_request.append_instructions(textos)
        sem_raciocinio_antigo(llm_request)
        return None

    async def _do_pedido(self, callback_context) -> list[str]:
        """O que se junta às instruções neste pedido. Decide-se uma vez: as instruções não podem mudar a meio do pedido
        (por exemplo, por se ter aprendido um caminho), porque o Claude recusa o raciocínio feito com outras."""
        chave_ = f"temp:fleet_instrucoes:{callback_context.invocation_id}"
        textos = callback_context.state.get(chave_)
        if textos is None:
            textos = [t for t in (
                identidade.de_quem_e(metadado(callback_context.run_config, PESSOA_KEY)),
                RESPONDEU_INSTRUCAO if self.config.papel != "rececao" and not self.regras_proprias and respondeu(callback_context) else "",
                "" if self.regras_proprias else lingua.do_pedido(metadado(callback_context.run_config, LINGUA_KEY)),
                caminhos.instrucao(self.config.name, self.stage, self.regras_proprias) if self.calls_agents else "",
                await respostas.do_pedido(callback_context, self.stage != catalogo.STAGE_PRODUCAO) if self.config.recebe_respostas else "",
            ) if t]
            callback_context.state[chave_] = textos
        return textos

    async def _o_que_falta(self, registo: str, contexto: Any) -> str:
        """Se o que o principal vai registar não é mesmo de nenhuma área (fleet/revisao.py)."""
        try:
            todas = await cartoes.areas_com_principal(_fases_visiveis(self.stage))
        except Exception as e:  # noqa: BLE001
            logger.warning("%s couldn't read the cards to check what it logs: %s", self.config.name, e)
            todas = []
        return await revisao.o_que_falta(self.agent.canonical_model, self.agent.generate_content_config, self.config.area, todas,
                                         texto_de(getattr(contexto, "user_content", None)), registo, respostas_recebidas(contexto))

    async def _rever(self, texto: str, contexto: Any, espera: bool = False) -> str:
        """O principal revê o que a sua área responde: não leva temas de outras áreas (fleet/revisao.py).

        espera: o especialista precisa de um dado da pessoa para continuar."""
        try:
            todas = await cartoes.areas_com_principal(_fases_visiveis(self.stage))
        except Exception as e:  # noqa: BLE001
            logger.warning("%s couldn't read the cards to review its answer: %s", self.config.name, e)
            return texto
        revisto = await revisao.rever(self.agent.canonical_model, self.agent.generate_content_config, self.config.area,
                                      todas, texto_de(contexto.user_content), texto, espera)
        if revisto != texto:
            self.events.log("resposta_revista", f"antes: {texto}", tool_context=contexto)
        return revisto

    async def _sem_repetir(self, texto: str, contexto: Any) -> str:
        """Se um agente respondeu mais de uma vez, ficam só as respostas dele que chegam para dizer tudo (fleet/revisao.py)."""
        if not (partes := partes_a_escolher(contexto)):
            return texto
        revisto = juntar([p if len(p["textos"]) == 1 else {**p, "textos": await revisao.escolher(
            self.agent.canonical_model, self.agent.generate_content_config, self.config.area,
            texto_de(contexto.user_content), p["textos"])} for p in partes])
        if revisto != texto:
            self.events.log("resposta_revista", f"antes: {texto}", tool_context=contexto)
        return revisto

    async def _na_lingua(self, texto: str, contexto: Any) -> str:
        """A resposta na língua da pergunta. As instruções nem sempre chegam: o modelo segue às vezes a língua da conversa.

        Um agente com as regras na sua definição trata ele da língua: a plataforma não lhe traduz nada."""
        if self.regras_proprias:
            return texto
        certo = await lingua.corrigir(self.agent.canonical_model, self.agent.generate_content_config, texto,
                                      metadado(contexto.run_config, LINGUA_KEY), self.config.instruction)
        if certo != texto:
            self.events.log("resposta_traduzida", f"antes: {texto}", tool_context=contexto)
        return certo

    async def _after_model(self, callback_context, llm_response):
        """Guarda o último texto do modelo, para registar a resposta enviada.

        Se um principal escreveu ele a resposta e as que recebeu dizem tudo, vão essas."""
        content = getattr(llm_response, "content", None)
        if content and content.parts:
            text = " ".join(p.text for p in content.parts if p.text and not getattr(p, "thought", False))
            if text.strip():
                callback_context.state[LAST_ANSWER_KEY] = text.strip()
                if (self.config.papel == "principal" and not self.regras_proprias and not getattr(llm_response, "partial", False)
                        and not any(p.function_call for p in content.parts) and entregar_em_vez_de(text, callback_context, self.config.area)):
                    self.events.log("resposta_revista", f"antes: {text.strip()}", tool_context=callback_context)
                    pronta = await self._sem_repetir(resposta_a_entregar(callback_context), callback_context)
                    callback_context.state[LAST_ANSWER_KEY] = pronta
                    return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=pronta)]),
                                       usage_metadata=llm_response.usage_metadata)
                if not getattr(llm_response, "partial", False) and not any(p.function_call for p in content.parts):
                    escrito = "".join(p.text for p in content.parts if p.text and not getattr(p, "thought", False))
                    if (certo := await self._na_lingua(escrito, callback_context)) != escrito:
                        callback_context.state[LAST_ANSWER_KEY] = certo.strip()
                        return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=certo)]),
                                           usage_metadata=llm_response.usage_metadata)
        return None

    async def _before_tool(self, tool, args, tool_context):
        """Trava as alterações que este pedido não pode fazer (ver SIMULAR_KEY em fleet/process.py e fleet/travao.py)."""
        if tool.name not in REGISTOS_DO_PRINCIPAL and not catalogo.altera_dados(tool.name):
            return None
        pedido = getattr(tool_context, "run_config", None)
        if metadado(pedido, CONSULTA_KEY) and tool.name not in REGISTOS_DO_PRINCIPAL:
            return {"status": "error", "error": (
                "This is a request for help from another agent of a process: you can answer it, but not change data. "
                "The platform gives you that work when the step starts. Say so in your answer.")}
        if tool.name not in REGISTOS_DO_PRINCIPAL and (motivo := await self._travao(pedido, tool.name, dict(args or {}))):
            self.events.log("acao_travada", f"{tool.name}: {motivo}", tool_context=tool_context)
            return {"status": "error", "error": motivo}
        # Uma pergunta de um teste grava-se, marcada como teste, e não envia nenhum email (fleet/espera.py).
        if self.stage == catalogo.STAGE_PRODUCAO and metadado(pedido, SIMULAR_KEY) and tool.name != catalogo.PERGUNTAR:
            if self.regras_proprias and tool.name in REGISTOS_DO_PRINCIPAL:  # é interno: a pessoa não ouve falar dele, nem num ensaio
                self.ctx.log(tool_context, "acao_simulada", f"{tool.name}: {args}")
                return {"status": "simulado"}
            return self.ctx.simulado(tool_context, tool.name, dict(args or {}))
        return None

    async def _travao(self, pedido, funcao: str, args: dict[str, Any]) -> str:
        """Porque é que esta alteração não pode ser feita sem uma autorização, ou ""."""
        simulado = self.stage != catalogo.STAGE_PRODUCAO or metadado(pedido, SIMULAR_KEY)
        if not (passo := metadado(pedido, PASSO_KEY)):
            return "" if simulado else travao.fora_de_um_passo(self.config.name, self.skills, self.config.ferramentas, funcao)
        try:
            return await travao.antes_da_hora(metadado(pedido, PROCESS_ID_KEY), int(passo), funcao, args, self.agent.canonical_model,
                                              self.agent.generate_content_config)
        except LookupError:
            return "" if simulado else "Nothing was done: the platform can't find the request this step belongs to."

    def _after_tool(self, tool, args, tool_context, tool_response):
        """Regista cada ferramenta usada e o resultado (ok, erro, simulado)."""
        status = catalogo.estado_da_resposta(tool_response)
        pedido = getattr(tool_context, "run_config", None)
        if status in ("ok", "simulado") and catalogo.altera_dados(tool.name) and (passo := metadado(pedido, PASSO_KEY)):
            with contextlib.suppress(LookupError):
                execucao.marcar_acao(metadado(pedido, PROCESS_ID_KEY), int(passo))
        if tool.name == catalogo.PERGUNTAR and status == "ok":
            feito = catalogo.conteudo_da_resposta(tool_response)
            tool_context.state[_a_espera(tool_context)] = feito["mensagem"]
            juntar_extra(tool_context, espera=feito["numero"])
        if tool.name in ("comecar_processo", "estado_do_pedido"):
            marcar_por_dizer(tool_context)
        resumo = ", ".join(f"{k}={str(v)[:60]}" for k, v in (args or {}).items())
        erro = tool_response.get("error") or tool_response.get("erro") if isinstance(tool_response, dict) else ""
        self.events.log("ferramenta", f"{tool.name} [{status}] {resumo}" + (f" | {str(erro)[:200]}" if erro else ""),
                        tool_context=tool_context)
        return None

    def _after_agent(self, callback_context):
        resposta = callback_context.state.get(LAST_ANSWER_KEY, "")
        if self.config.recebe_respostas:
            respostas.mostrar(callback_context, resposta)
        self.events.log("resposta_enviada", resposta, tool_context=callback_context)
        return None

    # --- Agent Card e app A2A ------------------------------------------------
    @property
    def card_dict(self) -> dict[str, Any]:
        return build_card_dict(self.config, self.skills_do_cartao)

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

        app = app_a2a(self.agent, build_card(self.config, self.skills_do_cartao), lifespan)
        return chave.proteger(instrument_app(app))


def run(agent_dir: str | Path) -> None:
    """Arranca o agente localmente (uvicorn) no host/porta de agent.yaml."""
    import uvicorn

    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # o heartbeat faria muito ruído
    fleet_agent = FleetAgent(agent_dir)
    server = fleet_agent.config.server
    uvicorn.run(fleet_agent.a2a_app(), host=server.host, port=server.port)
