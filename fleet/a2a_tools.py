"""Ferramentas para um agente descobrir e chamar outros agentes por A2A.

São dinâmicas: o agente procura no registo no momento do pedido, por isso passa a
usar agentes novos sem qualquer alteração ao seu código. Um caminho descoberto assim, e
que resultou, fica guardado para os pedidos seguintes até deixar de ser válido
(fleet/caminhos.py).
"""

from __future__ import annotations

import os
import re
from typing import Any

from google.adk.tools import ToolContext

from . import caminhos, registry_client, relacoes
from .agent_card import area_do_cartao, e_interno, e_principal, e_rececao
from .events import get_event_logger
from .process import PASSO_KEY, PROCESS_ID_KEY, cadeia_de_chamadas, current_process_id, que_segue
from .protocolo import EXTRA_KEY, Desistiu, Resposta, enviar, juntar_extra, pedido_a2a
from .texto import normalize

# Pesquisas no registo por pedido: sem limite, um agente pode ficar a pesquisar
# variações da mesma palavra (cada volta custa uma chamada ao modelo e outra ao registo).
MAX_PESQUISAS = int(os.environ.get("FLEET_MAX_PESQUISAS", "3"))
# Metadado A2A com o nome de quem chama (para o mapa de relações do portal).
CALLER_KEY = "caller"
# Metadado A2A com os agentes por onde o pedido já passou: nenhum volta a ser chamado
# (com todos a poderem pedir ajuda, dois agentes podiam ficar a passar o pedido um ao outro).
CADEIA_KEY = "cadeia"
PRODUCAO = "producao"


def _summary(entry: dict[str, Any]) -> dict[str, Any]:
    card = entry["card"]
    return {
        "name": card["name"],
        "description": card.get("description", ""),
        "skills": [
            {"name": s.get("name"), "description": s.get("description"), "tags": s.get("tags", []),
             **({"examples": s["examples"]} if s.get("examples") else {})}
            for s in card.get("skills", [])
        ],
    }


def visivel(card: dict[str, Any], area: str) -> bool:
    """Um agente de quem chama na área `area` consegue ver este?

    Principais e agentes sem área veem-se de todo o lado; os especialistas de uma
    área (etiqueta fleet-interno) só dentro dela. A receção de uma caixa de email não se vê
    de lado nenhum: distribui pedidos, e passar-lhe um era fazê-lo andar às voltas.
    """
    if e_rececao(card):
        return False
    if not e_interno(card) or e_principal(card):
        return True
    return bool(area.strip()) and normalize(area_do_cartao(card)).strip() == normalize(area).strip()


LISTADOS_KEY = "fleet_listados"  # vale para a conversa toda: o agente que se viu numa mensagem pode chamar-se noutra (CLAUDE.md)


def anotar_listados(tool_context: ToolContext, nomes: list[str]) -> None:
    """Agentes que uma lista feita a partir do registo mostrou nesta conversa: podem ser chamados."""
    tool_context.state[LISTADOS_KEY] = {**dict(tool_context.state.get(LISTADOS_KEY) or {}), **dict.fromkeys(nomes, True)}


# A linha com que um especialista diz, a quem reparte o pedido, que uma parte não é com ele. A pessoa nunca a vê.
POR_COBRIR = re.compile(r"^[ \t*_`>#-]*NOT COVERED:[ \t*_`]*(.*?)[ \t*_`]*$\n?", re.M | re.I)

# A linha com que um passo de um processo diz como acabou (fleet/execucao.py).
FIM_DE_PASSO = re.compile(r"^[ \t*_`>#-]*RESULT:[ \t*_`]*(?:DONE|WAITING FOR|MISSING|FAILED)\b.*$\n?", re.M)

# "NOT COVERED: none" quer dizer que não falta nada.
NADA = re.compile(
    r"(?!.*\b(?:except|but|apart from|exceto|salvo|a não ser|mas)\b)[\W_]*(?:"
    r"(?:none|nothing|n/?a|not applicable|nenhuma?|nada)\b(?: (?:of it|parts?|parte|identified))?(?:[\W_]*|\s*[.;,].*)"
    # Às vezes diz por extenso que não falta nada: "none of the parts fall outside", "nenhuma parte ficou fora".
    r"|(?:(?:none|no|nenhuma)(?: of the| das)? part[es]*|nothing (?:is|was|falls?|fell)|nada (?:está|fica|ficou|cai))\b.*"
    r"\b(?:outside|out of|fora)\b.*)", re.I)


def separar_por_cobrir(texto: str) -> tuple[str, list[str]]:
    """A resposta para a pessoa, sem as linhas NOT COVERED, e as partes que essas linhas dizem."""
    return POR_COBRIR.sub("", texto).strip(), [p for p in POR_COBRIR.findall(texto) if p and not NADA.fullmatch(p)]


def areas_que_responderam(contexto: Any, areas: list[str]) -> None:
    """As áreas que responderam a este pedido, para o chat as mostrar."""
    antes = (contexto.state.get(EXTRA_KEY) or {}).get("areas") or []
    juntar_extra(contexto, areas=list(dict.fromkeys([*antes, *(a for a in areas if a)])))


def make_a2a_tools(stage: str = PRODUCAO, area: str = "", encaminha: bool = False, papel: str = ""):
    """find_agents, call_agent e forget_agent para um agente numa fase.

    Em produção só se veem agentes de produção. Numa cópia de teste veem-se
    também os agentes em teste (preferidos aos de produção com o mesmo nome).
    area: a área de quem chama. Fora da área só se veem os agentes principais.
    encaminha: quem chama é o principal da área ou uma receção, que passa o trabalho em vez de o fazer.
    papel: o de quem chama.
    As ferramentas dizem só o que aconteceu. O que fazer com cada resposta, e a resposta final, é com quem chama (config.regras).
    """
    stages = PRODUCAO if stage == PRODUCAO else f"{stage},{PRODUCAO}"

    def _do_pedido(tool_context: ToolContext, o_que: str) -> dict[str, Any]:
        """Estado que só vale durante este pedido (ex.: agentes encontrados, agentes a evitar)."""
        return dict(tool_context.state.get(f"temp:fleet_{o_que}:{tool_context.invocation_id}") or {})

    def _anotar(tool_context: ToolContext, o_que: str, valor: dict[str, Any]) -> None:
        tool_context.state[f"temp:fleet_{o_que}:{tool_context.invocation_id}"] = valor

    def _registo_de_eventos(me: str):
        return get_event_logger(me if stage == PRODUCAO else f"{me}@{stage}")

    def _esquecer(me: str, alvo: str, motivo: str, process_id: str | None) -> None:
        if caminhos.esquecer(me, stage, alvo):
            _registo_de_eventos(me).log("caminho_esquecido", f"{alvo}: {motivo}", process_id=process_id)

    async def find_agents(capability: str, tool_context: ToolContext) -> dict[str, Any]:
        """Searches the registry for agents that have a capability.

        Args:
            capability: keyword or short phrase describing what is needed
                (e.g. "holidays", "labour code").

        Returns:
            List of agents found, with name, description and skills.
        """
        chave = f"temp:fleet_pesquisas:{tool_context.invocation_id}"
        feitas = int(tool_context.state.get(chave, 0) or 0)
        if MAX_PESQUISAS > 0 and feitas >= MAX_PESQUISAS:
            return {"status": "error", "error": f"Search limit reached ({MAX_PESQUISAS} searches for this request)."}
        tool_context.state[chave] = feitas + 1
        try:
            results = await registry_client.search(capability, stages)
        except Exception as e:  # noqa: BLE001
            return {"status": "error", "error": f"Registry unavailable: {e}"}
        me = tool_context.agent_name
        fora = {me, *cadeia_de_chamadas(getattr(tool_context, "run_config", None)), *_do_pedido(tool_context, "evitar")}
        agents = [_summary(r) for r in results if r["card"]["name"] not in fora and visivel(r["card"], area)]
        # Com que pesquisa se descobriu cada agente: a em que ele ficou mais acima.
        encontrados = _do_pedido(tool_context, "encontrados")
        for i, a in enumerate(agents):
            if a["name"] not in encontrados or i <= encontrados[a["name"]]["posicao"]:
                encontrados[a["name"]] = {"tema": capability, "posicao": i}
        _anotar(tool_context, "encontrados", encontrados)
        return {"status": "ok", "agents": agents}

    async def call_agent(agent_name: str, message: str, tool_context: ToolContext) -> dict[str, Any]:
        """Sends a request to another agent (over A2A) and returns its answer.

        Args:
            agent_name: the agent's name, copied from what a search or a list from the registry returned. It isn't the name of its area.
            message: the request, as that agent will read it.

        Returns:
            response: the agent's answer, and area: the area it belongs to. When they apply: not_covered, the parts it says are not its
            job; asks_person, it needs something only the person can give; waiting, the number of a request that waits for somebody else.
        """
        me = tool_context.agent_name
        events = _registo_de_eventos(me)
        process_id = current_process_id(tool_context)
        cadeia = [*cadeia_de_chamadas(getattr(tool_context, "run_config", None)), me]
        if agent_name in cadeia:
            return {"status": "error", "error": (
                f"'{agent_name}' already has this request and is waiting for your answer: it can't be called again in it."
            )}
        try:
            card_json = await registry_client.get_card(agent_name, stages)
        except Exception as e:  # noqa: BLE001
            return {"status": "error", "error": f"Registry unavailable: {e}"}
        if card_json is None:
            _esquecer(me, agent_name, "no longer in the registry", process_id)
            return {"status": "error", "error": f"Agent '{agent_name}' is not in the registry."}
        encontrado = _do_pedido(tool_context, "encontrados").get(agent_name)
        ref = None if encontrado else caminhos.referencia(me, stage, agent_name)
        # Uma referência de nascença, entre agentes do mesmo processo, vale também entre áreas.
        if not visivel(card_json, area) and not (ref and ref.get("nasceu_com")):
            _esquecer(me, agent_name, "no longer visible from this area", process_id)
            dono = area_do_cartao(card_json)
            return {"status": "error", "error": (
                f"'{agent_name}' is an internal specialist of the {dono} area. "
                "From other areas only the main agent can be called."
            )}

        if ref and not ref["preferencial"] and ref.get("assinatura") and ref["assinatura"] != caminhos.assinatura(card_json):
            _esquecer(me, agent_name, "what it does has changed", process_id)
            return {"status": "error", "error": f"What '{agent_name}' does has changed since you last used it."}

        context_key, task_key = f"a2a_context:{agent_name}", f"a2a_task:{agent_name}"
        # Um agente não se chama por se saber o nome: ou foi encontrado pelo cartão neste pedido,
        # ou há uma referência guardada, ou esta conversa já o tinha encontrado.
        if not (encontrado or ref or agent_name in (tool_context.state.get(LISTADOS_KEY) or {}) or tool_context.state.get(context_key)):
            return {"status": "error", "error": (
                f"You have not found '{agent_name}' yet: a name is not enough. "
                "Only an agent whose card a search or a list showed you can be called."
            )}
        meta: dict[str, Any] = {CALLER_KEY: me, CADEIA_KEY: ",".join(cadeia),
                                **que_segue(getattr(tool_context, "run_config", None), stage != PRODUCAO, encaminha)}
        if process_id:
            meta[PROCESS_ID_KEY] = process_id
        relacoes.registar(me, agent_name, stage, message)
        request = pedido_a2a(message, meta, tool_context.state.get(context_key), tool_context.state.get(task_key))

        events.log("chamada_agente", f"{agent_name}: {message}", process_id=process_id)
        try:
            answer, context_id, pergunta, extra = Resposta(*await enviar(card_json, request))
        except Exception as e:  # noqa: BLE001
            events.log("erro_chamada_agente", f"{agent_name}: {e}", process_id=process_id)
            tool_context.state[task_key] = ""
            if isinstance(e, Desistiu):
                tool_context.state[context_key] = ""
            # Pode ter sido apagado há pouco: a cache do registo ainda o mostraria.
            registry_client.limpar_cache()
            _anotar(tool_context, "evitar", {**_do_pedido(tool_context, "evitar"), agent_name: "failed"})
            preferencial = (caminhos.decisoes(me).get(agent_name) or {}).get("decisao") == caminhos.PREFERENCIAL
            if not preferencial:  # um preferencial só sai se desaparecer do registo
                _esquecer(me, agent_name, "the call failed", process_id)
            return {"status": "error", "error": f"The call to '{agent_name}' failed: {e}."}

        if context_id:
            # Próximas chamadas ao mesmo agente continuam a mesma conversa.
            tool_context.state[context_key] = context_id
        tool_context.state[task_key] = pergunta
        events.log("resposta_agente", f"{agent_name}: {answer}", process_id=process_id)
        if PASSO_KEY not in meta:  # fora de um processo, a linha do resultado de um passo não diz nada a ninguém
            answer = FIM_DE_PASSO.sub("", answer).strip()
        numero = str(extra.get("espera") or "")
        if numero:
            juntar_extra(tool_context, espera=numero)
        answer, por_cobrir = separar_por_cobrir(answer)
        if papel == "rececao":
            areas_que_responderam(tool_context, [area_do_cartao(card_json)])
        if ref and ref.get("nasceu_com") and answer.strip():
            caminhos.confirmar(me, stage, agent_name, card_json)
        # Só se guarda um caminho que este pedido descobriu por pesquisa e que respondeu.
        if encontrado and answer.strip() and caminhos.guardar(
            me, stage, agent_name, encontrado["tema"], card_json, process_id or ""
        ):
            events.log("caminho_guardado", f"{agent_name}: {encontrado['tema']}", process_id=process_id)
        return {"status": "ok", "agent": agent_name, "area": area_do_cartao(card_json), "response": answer,
                **({"not_covered": por_cobrir} if por_cobrir else {}), **({"asks_person": True} if pergunta else {}),
                **({"waiting": numero} if numero else {})}

    async def forget_agent(agent_name: str, reason: str, tool_context: ToolContext) -> dict[str, Any]:
        """Forgets an agent you had kept from earlier requests, when it says the subject is not its job.

        After this, search again with find_agents.

        Args:
            agent_name: the agent that turned out not to be the right one.
            reason: what it answered, in a few words.

        Returns:
            status.
        """
        me = tool_context.agent_name
        _anotar(tool_context, "evitar", {**_do_pedido(tool_context, "evitar"), agent_name: "not its job"})
        ref = caminhos.referencia(me, stage, agent_name)
        if ref and ref["preferencial"]:
            return {"status": "ok", "note": "The owner chose to keep it as preferred, so it stays."}
        _esquecer(me, agent_name, reason, current_process_id(tool_context))
        return {"status": "ok"}

    return find_agents, call_agent, forget_agent


find_agents, call_agent, forget_agent = make_a2a_tools(PRODUCAO)
