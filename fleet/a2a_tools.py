"""Ferramentas para um agente descobrir e chamar outros agentes por A2A.

São dinâmicas: o agente procura no registo no momento do pedido, por isso passa a
usar agentes novos sem qualquer alteração ao seu código. Um caminho descoberto assim, e
que resultou, fica guardado para os pedidos seguintes até deixar de ser válido
(fleet/caminhos.py).
"""

from __future__ import annotations

import os
import re
import uuid
from typing import Any, Awaitable, Callable

from google.adk.tools import ToolContext

from . import caminhos, registry_client, relacoes
from .agent_card import area_do_cartao, e_interno, e_principal, e_rececao
from .events import get_event_logger
from .process import LINGUA_KEY, PARTE_KEY, PASSO_KEY, PROCESS_ID_KEY, cadeia_de_chamadas, current_process_id, lingua_valida, metadado, que_segue
from .protocolo import EXTRA_KEY, Desistiu, Resposta, enviar, juntar_extra, marcar_pergunta, pedido_a2a
from .texto import normalize

# Pesquisas no registo por pedido: sem limite, um agente pode ficar a pesquisar
# variações da mesma palavra (cada volta custa uma chamada ao modelo e outra ao registo).
MAX_PESQUISAS = int(os.environ.get("FLEET_MAX_PESQUISAS", "3"))
# Metadado A2A com o nome de quem chama (para o mapa de relações do portal).
CALLER_KEY = "caller"
# Metadado A2A com os agentes por onde o pedido já passou: nenhum volta a ser chamado
# (com todos a poderem pedir ajuda, dois agentes podiam ficar a passar o pedido um ao outro).
CADEIA_KEY = "cadeia"
PESQUISAR = "Look for another agent with find_agents."
PRODUCAO = "producao"
# O que um principal fica a saber quando o especialista perguntou a alguém e terminou (fleet/espera.py).
A_ESPERA = ("The request {numero} now waits for somebody's answer. This response already tells the requester its number and until when: give it "
            "word for word. Don't ask the requester or anybody else for that answer, don't call the agent again for this part, and don't say it is done.")


# Para um agente com as regras na sua definição: como se usa a ferramenta, sem o que ele deve dizer.
CALL_AGENT_DOC = """Sends a request to another agent (over A2A) and returns its answer.

    Args:
        agent_name: the agent's name, copied from what a search or a list from the registry returned. It isn't the name of its area.
        message: the request, as that agent will read it.

    Returns:
        response: the agent's answer, and area: the area it belongs to. When they apply: not_covered, the parts it says are not its
        job; asks_person, it needs something only the person can give; waiting, the number of a request that waits for somebody else.
    """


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


def _chave_entrega(contexto: Any) -> str:
    return f"temp:fleet_entrega:{contexto.invocation_id}"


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


# Vai no fim do pedido, e não nas instruções do especialista: junto da pergunta pesa mais do que as regras dele.
REPARTE_NOTA = """

[From the agent that passes you this request, not from the person: if any part of it is not your job, another agent is
already answering that part. Answer yours only. Don't mention the other part, don't say that you can't answer or
confirm it, and don't send the person to HR for it, even if your instructions tell you to. Tell me instead, in one extra
last line that the person won't see, always starting with these two English words:
NOT COVERED: the part that is not your job
Leave that line out if the whole request is your job.]"""


def separar_por_cobrir(texto: str) -> tuple[str, list[str]]:
    """A resposta para a pessoa, sem as linhas NOT COVERED, e as partes que essas linhas dizem."""
    return POR_COBRIR.sub("", texto).strip(), [p for p in POR_COBRIR.findall(texto) if p and not NADA.fullmatch(p)]


def guardar_resposta(tool_context: ToolContext, de: str, area: str, texto: str, por_cobrir: list[str] | None = None,
                     pergunta: bool = False) -> None:
    """Guarda a resposta de um agente (ou de uma área) a este pedido, para entregar_respostas a poder dar.

    Cada chamada tem a sua chave: chamadas em paralelo, ou duas ao mesmo agente, não se apagam umas às outras."""
    if texto.strip():
        chave = f"{_prefixo_respostas(tool_context)}{getattr(tool_context, 'function_call_id', None) or uuid.uuid4().hex}"
        tool_context.state[chave] = {"de": de, "area": area, "texto": texto.strip(), "por_cobrir": por_cobrir or [],
                                     "pergunta": pergunta}


def areas_que_responderam(contexto: Any, areas: list[str]) -> None:
    """As áreas que responderam a este pedido, para o chat as mostrar."""
    antes = (contexto.state.get(EXTRA_KEY) or {}).get("areas") or []
    juntar_extra(contexto, areas=list(dict.fromkeys([*antes, *(a for a in areas if a)])))


def _prefixo_respostas(tool_context: Any) -> str:
    return f"temp:fleet_resposta:{tool_context.invocation_id}:"


def _respostas(tool_context: ToolContext) -> list[dict[str, Any]]:
    estado, prefixo = tool_context.state, _prefixo_respostas(tool_context)
    return [v for k, v in (estado.to_dict() if hasattr(estado, "to_dict") else estado).items() if k.startswith(prefixo)]


def respostas_de(tool_context: ToolContext, de: str) -> list[dict[str, Any]]:
    """As respostas de um agente (ou de uma área) neste pedido, sem repetir as iguais."""
    return list({v["texto"]: v for v in _respostas(tool_context) if v["de"] == de}.values())


def respostas_recebidas(tool_context: ToolContext) -> list[str]:
    """O que os agentes já responderam a este pedido."""
    return [r["texto"] for r in _respostas(tool_context)]


def entregar(contexto: Any, texto: str) -> None:
    """Deixa pronta a resposta deste pedido: a pessoa recebe-a tal e qual, sem o modelo a escrever outra vez."""
    contexto.state[_chave_entrega(contexto)] = texto


# Quantas vezes, por pedido, se recusa uma entrega por faltar uma parte. Depois entrega-se o que há.
MAX_RECUSAS = 1


def _recusar(tool_context: ToolContext, falta: list[str]) -> dict[str, Any] | None:
    chave = f"{_chave_entrega(tool_context)}:recusas"
    recusas = int(tool_context.state.get(chave) or 0)
    if recusas >= MAX_RECUSAS:
        return None
    tool_context.state[chave] = recusas + 1
    marcar_por_dizer(tool_context)
    return {"status": "error", "error": (
        f"Not finished: no answer yet to {'; '.join(falta)}. If the person asked for it, ask the agent or the area that "
        "owns it, with only that part; if no area handles it, log it with registar_sem_dono, "
        "finish again and say so in \"nota\". If the person didn't "
        "ask for it, or whoever sent you the request is getting it elsewhere, finish again with an empty list and no nota.")}


def entregar_respostas(agentes: list[str], tool_context: ToolContext,
                       partes_sem_resposta: list[str] | None = None, nota: str = "") -> dict[str, Any]:
    """Ends the request: the platform gives the requester the answers of these agents, word for word.

    Use it as soon as the answers you got with call_agent cover the request. Don't write the reply yourself then:
    rewriting loses conditions and figures. Do write it yourself if an answer is not only in the language of the
    person's question.

    Args:
        agentes: names of the agents whose answers make up the reply, in the order they should come: as many as it
            takes. With more than one area, the answers go under the name of each area.
        partes_sem_resposta: always check it: the parts the person asked for that these answers don't cover, such as
            one in not_covered. Only what the person asked, not what you would add. An empty list when every part is
            answered.
        nota: only when a part has no answer, because no area handles it or its area doesn't have the information: one
            sentence for the person, in their language, that says so. It goes
            after the answers. Never for something the person didn't ask. Don't talk about agents, tools or the platform in it.

    Returns:
        status. After ok there is nothing left to do.
    """
    if metadado(getattr(tool_context, "run_config", None), PARTE_KEY):
        partes_sem_resposta, nota = [], ""  # quem passou o pedido trata do resto
    falta = [str(p) for p in partes_sem_resposta or [] if str(p).strip()]
    if falta and not nota.strip() and (recusa := _recusar(tool_context, falta)):
        return recusa
    # A nota só serve para uma parte sem resposta, e essa passa sempre por registar_sem_dono.
    com_nota, recusada = (f"{_chave_entrega(tool_context)}:{k}" for k in ("com_nota", "nota_recusada"))
    if nota.strip() and not tool_context.state.get(com_nota) and not tool_context.state.get(recusada):
        tool_context.state[recusada] = True
        return {"status": "error", "error": (
            "nota is only for something the person asked and that no area handles, and no such part was logged. If there is "
            "one, log it with registar_sem_dono and finish again with the note. Otherwise finish again without nota.")}
    respostas = {n: respostas_de(tool_context, n) for n in dict.fromkeys(agentes)}
    if falta := [n for n, r in respostas.items() if not r]:
        marcar_por_dizer(tool_context)
        return {"status": "error", "error": f"No answer from {', '.join(falta)} in this request: call them first."}
    if not respostas:
        return {"status": "error", "error": "Say which agents' answers to give."}
    # Um agente disse que uma parte não é com ele e não se perguntou a mais ninguém: essa parte ficou por responder.
    por_cobrir = [p for r in respostas.values() for x in r for p in x.get("por_cobrir") or []]
    if (por_cobrir and not nota.strip() and not metadado(getattr(tool_context, "run_config", None), PARTE_KEY)
            and len({r["de"] for r in _respostas(tool_context)}) == 1 and (recusa := _recusar(tool_context, por_cobrir))):
        return recusa
    partes = [{"area": r[0]["area"] or nome, "textos": [x["texto"] for x in r]} for nome, r in respostas.items()]
    entregar(tool_context, juntar(partes))
    # Um agente respondeu mais de uma vez: a revisão escolhe as respostas que chegam para dizer tudo (fleet/revisao.py).
    tool_context.state[f"{_chave_entrega(tool_context)}:partes"] = partes if any(len(r) > 1 for r in respostas.values()) else []
    if any(x.get("pergunta") for r in respostas.values() for x in r):
        marcar_pergunta(tool_context)  # um dos agentes precisa da resposta da pessoa para continuar
    tool_context.state[f"{_chave_entrega(tool_context)}:nota"] = nota.strip()
    return {"status": "ok"}


def marcar_sem_dono(contexto: Any) -> None:
    """Ficou registada uma parte que nenhuma área trata: a nota no fim da resposta pode dizê-lo."""
    contexto.state[f"{_chave_entrega(contexto)}:registado"] = True
    permitir_nota(contexto)


def ficou_registado(contexto: Any) -> bool:
    """Se neste pedido ficou alguma coisa registada como sem dono ou para triagem."""
    return bool(contexto.state.get(f"{_chave_entrega(contexto)}:registado"))


def permitir_nota(contexto: Any) -> None:
    """Uma parte ficou sem resposta, porque ninguém trata dela ou porque a área não tem a informação: a nota di-lo."""
    contexto.state[f"{_chave_entrega(contexto)}:com_nota"] = True
    marcar_por_dizer(contexto)


def marcar_por_dizer(contexto: Any) -> None:
    """Aconteceu neste pedido uma coisa que não está nas respostas dos agentes: só o texto do principal a diz."""
    contexto.state[f"{_chave_entrega(contexto)}:por_dizer"] = True


def entregar_em_vez_de(texto: str, contexto: Any, area: str = "") -> bool:
    """O principal escreveu ele a resposta, em vez de entregar as que recebeu: entregam-se essas, se dizem tudo.

    Reescrever fazia-o juntar conclusões, conselhos e "não consegui" que nenhuma área disse (medido a 2026-12-25).
    Fica o texto dele quando pergunta alguma coisa, quando falta uma parte, quando um agente falhou, ou quando registou
    um pedido ou começou um processo."""
    respostas = _respostas(contexto)
    if not respostas:
        return False
    if not metadado(getattr(contexto, "run_config", None), PARTE_KEY) and (
            "?" in texto or contexto.state.get(f"{_chave_entrega(contexto)}:por_dizer")):
        return False
    primeiro = sorted(respostas, key=lambda r: normalize(r["area"]) != normalize(area))  # a sua área vem primeiro
    return entregar_respostas([r["de"] for r in primeiro], contexto)["status"] == "ok"


def juntar(partes: list[dict[str, Any]]) -> str:
    """As respostas de cada agente ({area, textos}), debaixo do nome da área quando há mais de uma."""
    por_area: dict[str, list[str]] = {}
    for p in partes:
        por_area.setdefault(p["area"], []).extend(p["textos"])
    return ("\n\n".join(t for textos in por_area.values() for t in textos) if len(por_area) == 1 else
            "\n\n".join(f"**{area}**\n\n" + "\n\n".join(textos) for area, textos in por_area.items()))


def partes_a_escolher(contexto: Any) -> list[dict[str, Any]]:
    """As partes da resposta pronta, se algum agente respondeu mais de uma vez: podem dizer o mesmo."""
    return list(contexto.state.get(f"{_chave_entrega(contexto)}:partes") or [])


def nota_a_entregar(contexto: Any) -> str:
    """A frase que o principal quer juntar no fim da resposta, ou ""."""
    return str(contexto.state.get(f"{_chave_entrega(contexto)}:nota") or "")


def resposta_a_entregar(callback_context: Any) -> str:
    """A resposta que entregar_respostas deixou pronta neste pedido, ou ""."""
    return str(callback_context.state.get(_chave_entrega(callback_context)) or "")


def make_a2a_tools(stage: str = PRODUCAO, area: str = "", encaminha: bool = False,
                   rever: Callable[[str, ToolContext, bool], Awaitable[str]] | None = None, papel: str = "", so_factos: bool = False):
    """find_agents, call_agent e forget_agent para um agente numa fase.

    Em produção só se veem agentes de produção. Numa cópia de teste veem-se
    também os agentes em teste (preferidos aos de produção com o mesmo nome).
    area: a área de quem chama. Fora da área só se veem os agentes principais.
    encaminha: quem chama é o principal da área, que passa o trabalho em vez de o fazer.
    so_factos: quem chama tem as regras na sua definição (config.regras). As ferramentas dizem-lhe só o que aconteceu, e é ele
        que decide o que fazer com cada resposta e que escreve a resposta final. papel: o de quem chama, nesse caso.
    """
    stages = PRODUCAO if stage == PRODUCAO else f"{stage},{PRODUCAO}"

    def _dica(texto: str) -> str:
        return "" if so_factos else f" {texto}"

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
            return {"status": "error", "error": (
                f"Search limit reached ({MAX_PESQUISAS} searches for this request)." + _dica(
                    "Do not search again: use the agents you already found, or say clearly that no agent handles it "
                    "(a main agent uses registar_sem_dono).")
            )}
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

    async def call_agent(agent_name: str, message: str, tool_context: ToolContext, language: str = "") -> dict[str, Any]:
        """Sends a request to another agent (over A2A) and returns its answer.

        Use find_agents first, to know which agents exist, unless you already know the
        agent from an earlier request.

        Args:
            agent_name: agent name, as returned by find_agents.
            message: the request, with all the context needed. Keep the person's own words, in the language they
                wrote them in: never translate them. If only a part is for this agent, send that part alone: don't quote
                the rest of the request, nor what another area answered, unless this part depends on it.
            language: always give it: the language the person wrote their question in, in English (e.g. "Portuguese").

        Returns:
            The other agent's text answer.
        """
        me = tool_context.agent_name
        events = _registo_de_eventos(me)
        process_id = current_process_id(tool_context)
        cadeia = [*cadeia_de_chamadas(getattr(tool_context, "run_config", None)), me]
        so_a_minha_parte = metadado(getattr(tool_context, "run_config", None), PARTE_KEY)
        if agent_name in cadeia:
            return {"status": "error", "error": (
                f"'{agent_name}' already has this request and is waiting for your answer: "
                + ("it can't be called again in it." if so_factos else
                   "don't send it back. Answer only your own part and leave the rest out: it is being handled.")
            )}
        try:
            card_json = await registry_client.get_card(agent_name, stages)
        except Exception as e:  # noqa: BLE001
            return {"status": "error", "error": f"Registry unavailable: {e}"}
        if so_a_minha_parte and not so_factos and card_json and e_principal(card_json):
            return {"status": "error", "error": (
                "Another area's main agent passed you only your area's part and asks the other areas itself. "
                "Answer your own part and leave the rest out, without mentioning it.")}
        if card_json is None:
            _esquecer(me, agent_name, "no longer in the registry", process_id)
            return {"status": "error", "error": f"Agent '{agent_name}' is not in the registry." + _dica(PESQUISAR)}
        encontrado = _do_pedido(tool_context, "encontrados").get(agent_name)
        ref = None if encontrado else caminhos.referencia(me, stage, agent_name)
        # Uma referência de nascença, entre agentes do mesmo processo, vale também entre áreas.
        if not visivel(card_json, area) and not (ref and ref.get("nasceu_com")):
            _esquecer(me, agent_name, "no longer visible from this area", process_id)
            dono = area_do_cartao(card_json)
            return {"status": "error", "error": (
                f"'{agent_name}' is an internal specialist of the {dono} area." + (
                    " From other areas only the main agent can be called." if so_factos else
                    f" Talk to that area's main agent (look for it with find_agents \"{dono}\").")
            )}

        if ref and not ref["preferencial"] and ref.get("assinatura") and ref["assinatura"] != caminhos.assinatura(card_json):
            _esquecer(me, agent_name, "what it does has changed", process_id)
            return {"status": "error", "error": (
                f"What '{agent_name}' does has changed since you last used it."
                + _dica("Search again with find_agents (it may still be the right one).")
            )}

        context_key, task_key = f"a2a_context:{agent_name}", f"a2a_task:{agent_name}"
        # Um agente não se chama por se saber o nome: ou foi encontrado pelo cartão neste pedido,
        # ou há uma referência guardada, ou esta conversa já o tinha encontrado.
        if not (encontrado or ref or agent_name in (tool_context.state.get(LISTADOS_KEY) or {}) or tool_context.state.get(context_key)):
            return {"status": "error", "error": (
                f"You have not found '{agent_name}' yet: a name is not enough."
                + (" Only an agent whose card a search or a list showed you can be called." if so_factos else
                   " Search with find_agents for what you need done, and call the agent whose card fits.")
            )}
        meta: dict[str, Any] = {CALLER_KEY: me, CADEIA_KEY: ",".join(cadeia),
                                **que_segue(getattr(tool_context, "run_config", None), stage != PRODUCAO, encaminha)}
        if not meta.get(LINGUA_KEY) and (lingua := lingua_valida(language)):
            meta[LINGUA_KEY] = lingua
        if process_id:
            meta[PROCESS_ID_KEY] = process_id
        if (rever or papel == "principal") and e_principal(card_json):
            meta[PARTE_KEY] = "1"
        relacoes.registar(me, agent_name, stage, message)
        reparte = encaminha and not so_factos and PASSO_KEY not in meta and not e_principal(card_json)
        request = pedido_a2a(message + REPARTE_NOTA if reparte else message, meta, tool_context.state.get(context_key),
                             tool_context.state.get(task_key))

        events.log("chamada_agente", f"{agent_name}: {message}", process_id=process_id)
        try:
            answer, context_id, pergunta, extra = Resposta(*await enviar(card_json, request))
        except Exception as e:  # noqa: BLE001
            events.log("erro_chamada_agente", f"{agent_name}: {e}", process_id=process_id)
            marcar_por_dizer(tool_context)
            tool_context.state[task_key] = ""
            if isinstance(e, Desistiu):
                tool_context.state[context_key] = ""
            # Pode ter sido apagado há pouco: a cache do registo ainda o mostraria.
            registry_client.limpar_cache()
            _anotar(tool_context, "evitar", {**_do_pedido(tool_context, "evitar"), agent_name: "failed"})
            preferencial = (caminhos.decisoes(me).get(agent_name) or {}).get("decisao") == caminhos.PREFERENCIAL
            if not preferencial:  # um preferencial só sai se desaparecer do registo
                _esquecer(me, agent_name, "the call failed", process_id)
            return {"status": "error", "error": f"The call to '{agent_name}' failed: {e}." + _dica(PESQUISAR)}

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
        answer, por_cobrir = separar_por_cobrir(answer) if encaminha or so_factos else (answer, [])
        # O principal revê o que a sua área responde; as outras áreas já reviram o seu.
        if rever and answer.strip() and not e_principal(card_json):
            revisto = await rever(answer, tool_context, bool(pergunta))
            # O pedido ficou à espera de alguém: a pessoa tem de ficar a saber o número dele.
            answer = answer if numero and numero not in revisto else revisto
            if not answer:
                return {"status": "ok", "agent": agent_name, "response": "", "not_covered": por_cobrir or [message],
                        "next": "Nothing in its answer is your area's subject. Ask the area that owns what is in not_covered, "
                                "unless you already did, and leave this agent out of entregar_respostas."}
        if so_factos and papel == "rececao":
            areas_que_responderam(tool_context, [area_do_cartao(card_json)])
        if encaminha and not so_factos:
            guardar_resposta(tool_context, agent_name, area_do_cartao(card_json), answer, por_cobrir, bool(pergunta))
        if ref and ref.get("nasceu_com") and answer.strip():
            caminhos.confirmar(me, stage, agent_name, card_json)
        # Só se guarda um caminho que este pedido descobriu por pesquisa e que respondeu.
        if encontrado and answer.strip() and caminhos.guardar(
            me, stage, agent_name, encontrado["tema"], card_json, process_id or ""
        ):
            events.log("caminho_guardado", f"{agent_name}: {encontrado['tema']}", process_id=process_id)
        if so_factos:
            return {"status": "ok", "agent": agent_name, "area": area_do_cartao(card_json), "response": answer,
                    **({"not_covered": por_cobrir} if por_cobrir else {}), **({"asks_person": True} if pergunta else {}),
                    **({"waiting": numero} if numero else {})}
        if por_cobrir:
            return {"status": "ok", "agent": agent_name, "response": answer, "not_covered": por_cobrir,
                    **({"waiting": A_ESPERA.format(numero=numero)} if numero else {}),
                    "next": "Ask who owns what is in not_covered, with only that part, unless you already did."}
        return {"status": "ok", "agent": agent_name, "response": answer,
                **({"waiting": A_ESPERA.format(numero=numero)} if numero else {})}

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
            return {"status": "ok", "note": f"The owner chose to keep it as preferred, so it stays." + _dica(f"For this request, {PESQUISAR.lower()}")}
        _esquecer(me, agent_name, reason, current_process_id(tool_context))
        return {"status": "ok"} if so_factos else {"status": "ok", "note": PESQUISAR}

    if not so_factos:
        return find_agents, call_agent, forget_agent

    async def chamar(agent_name: str, message: str, tool_context: ToolContext) -> dict[str, Any]:  # a língua vai na mensagem
        return await call_agent(agent_name, message, tool_context)

    chamar.__name__, chamar.__doc__ = "call_agent", CALL_AGENT_DOC
    return find_agents, chamar, forget_agent


find_agents, call_agent, forget_agent = make_a2a_tools(PRODUCAO)
