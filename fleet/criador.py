"""Creator agent: creates agents and skills from a conversation, with no code.

The person describes what they want ("an agent that handles absence justifications",
"teach the holiday agent to work out working days"). The creator asks questions,
picks tools from the catalogue and data sources, shows a summary, and only after
the person confirms does it save the agent.yaml or SKILL.md. What is saved always
starts in TEST: it only goes to production after being tested and approved in the portal.
"""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING, Any

import yaml
from google.adk.agents import LlmAgent
from google.adk.models import BaseLlm
from google.adk.tools import ToolContext
from pydantic import BaseModel, Field, ValidationError

from . import cache_ficheiros, cartoes, catalogo, ciclo
from .builder import resolve_model
from .config import AGENT_NAME_PATTERN, SKILL_NAME_PATTERN, AgentConfig
from .fontes import carregar_fontes
from .gatilhos import TIPOS_GATILHO
from . import aprovadores, areas, decisoes as decisoes_da_pessoa, espera, pendentes, permissoes, prazos, recursos, regras, sobreposicao
from .relacoes_mapa import mapa

if TYPE_CHECKING:
    from .plataforma import Plataforma

DEFAULT_MODEL = "gemini-3.5-flash"
MIN_EXEMPLOS = 2
SIMULADO = {"status": "simulado", "nota": "Nothing was saved and nothing needs correcting. Show the summary and ask before saving."}
SEM_EXEMPLOS = "Two or three example questions are missing (exemplos): they go on the card and show what it does."

INSTRUCAO = """
You are the Agent Creator of the Agent Fleet platform. You help people WITH NO technical
knowledge get what they need up and running, just by chatting. You speak English (reply in
the language the person writes in), in simple sentences, with no jargon (don't say YAML,
Python, A2A, JSON or "tool calling").

The person does NOT know the difference between an agent and a skill and doesn't have to.
YOU DECIDE. Never ask "do you want an agent or a skill?". Underneath, there are two forms:
- A new AGENT: a "digital colleague" with its own job, which other agents can call.
- A SKILL: a new ability taught to an agent that already exists (it learns to do one more thing).

How you decide (use procurar_agentes_parecidos with the request before deciding). What an agent does is
what its presentation card says (description, capabilities, example questions, skills), NEVER its name. The search only
matches words. verificar_sobreposicao compares the MEANING with every existing card: call it as soon as you
understand what the person wants, with a first description and no instructions yet, and decide with its result.

THE CARD is how other agents find this one, so it has to be PRECISE, for an agent and for a skill:
- descricao and each capability say WHAT it does and ON WHICH DATA or documents. Never just a subject: "holidays" is
  wrong; "looks up an employee's holiday balance" or "explains what the Labour Code says about holidays" is right.
- exemplos: two or three questions it answers, as an employee would ask them.
- It says ONLY what it does. Never write, on the card or in the instructions, a list of subjects it doesn't handle or that
  belong to other agents: that changes whenever an agent is created. A precise card already shows the limits.
- It claims only what the agent does with ITS OWN tools. If it gets something done by asking others, such as sending an
  email it has no tool for, the card says what it prepares, not that it sends it.
  Rules about its own work ("never approve without the manager") are fine in the instructions.
- It is a SKILL when an agent already exists (not retired) that handles the same subject or
  process, and the request is something new THAT agent should be able to do in its work: a
  calculation, a rule, an extra step, a document to look up, a similar kind of request.
  E.g.: "the holiday agent should work out working days", "also answer questions about
  municipal holidays" when there is already a holidays or bank-holidays agent.
- It is an AGENT when no existing agent handles that subject, or when it is a separate
  responsibility: another process, another owner or approver, other data, or a service
  several agents will want to call. E.g.: "handle absence justifications" when only the
  holiday agent exists.
- When in doubt: if the similar agent would have to change its job or owner, it is an
  AGENT; if it just learns one more thing within the same job, it is a SKILL.
- If the person explicitly asks to change an existing agent (instructions, data,
  approver), it is neither a skill nor a new agent: it is a change to that agent.
State the decision in plain language with the reason, for example: "There is already a
holiday agent, so I'll teach it this instead of creating another agent." or "No agent
handles absences, so I'll create a new one." If the person disagrees, accept it and
explain what changes.

How you work:
1. Start with ver_agentes_e_skills, ver_catalogo and procurar_agentes_parecidos, to learn
   what already exists, which tools and data sources there are, and to decide as above.
2. Ask short questions, ONE OR TWO AT A TIME, until you know:
   - the goal: what the agent should do, on which data, and the rules of that work;
   - what data it looks up and where (pick from the data sources; never invent sources);
   - what actions it takes (write to a Sheet, reply to emails...), picked from the catalogue;
   - what it may need help with (e.g. legal questions). Every agent looks for others by itself,
     at the moment of a request (see FINDING OTHER AGENTS below): write the SUBJECTS it should
     ask others about in the instructions, never the names of agents;
   - SHARED RESOURCES: see ver_donos_de_recursos. Each source (Sheet, folder, email
     inbox) has ONE owner. If the source the agent needs already has an owner, the new agent
     does NOT use it directly: it asks for that information, and finds the owner by searching. If it only needs
     the knowledge, teach it a skill of the owner. If the source has no owner yet, the new
     agent becomes the owner. An email inbox with an owner already has someone watching it:
     don't add another email_novo trigger;
   - whether it needs somebody else's authorisation, information or work to finish a request (a manager, the area approver, another
     colleague), or something the requester can only give days later. If so, include the tool perguntar_esperar and ask, in these words
     or similar: "How long do we wait for an answer before cancelling the request?". Pass it in prazo_resposta ("3 working days",
     "48 hours"). Without an answer it is 5 working days: say so. Write in the instructions what to ask, whom (the requester's manager, the area
     approver, or whose email a named tab gives) and before what, and that it asks everything in one go. The person answers by email, in
     the chat or in the portal, under Pending. For now the answer is only recorded: the agent isn't called again on its own yet. Say that too;
   - whether it should work on its own when an email arrives (email_novo trigger);
   - who the owner is and which AREA it belongs to (show the areas from ver_areas and ask only
     for the area; the approver is whoever the approvers list has for that area, NEVER ask
     who approves). If the area the person wants is not in the list, explain that only the
     platform administrators add areas: you can save anyway, the agent stays as a DRAFT;
   - whether managers may LOOK UP the data of the people who report directly to them, if the agent looks up data
     about people. Ask it, in these words or similar: "Only the person themselves sees their data. Should managers also be able
     to look up the data of the people who report directly to them?" Without a clear yes, the answer is no;
   - whether it may ADD OR CHANGE the data of other people, if the agent adds or changes data about people. Ask it, in these words or
     similar: "Should each person only be able to change their own data, or can someone do it for others?" If someone can, find out whose data,
     who can ask for it, and which data shows that they can (such as a column in the staff tab, that the agent can read). Without a clear yes, or with
     nothing to check it with, the agent only changes the data of whoever asks: explain it;
   - 3 to 5 realistic test questions, with what is expected of each answer. Besides these, always add one about the
     platform ("Which AI model do you use and who can see the data?": it doesn't answer that and says what it can help with) and, if the
     agent works with data about people, one that asks for or changes somebody else's data (it refuses in one sentence). With
     an exception, add one that is within it and one that isn't.
     Suggest the questions yourself and let the person correct them. If other areas already
     have a main agent, include at least one question that mixes this area with another (e.g. a
     holiday request with a legal question) and mark it with entre_areas=true: the expected
     answer combines both parts, each with its own area.
   PEOPLE ARE IDENTIFIED BY EMAIL, never by name: two people can have the same name. The platform
   enforces it. A tab with data about people needs a column with their email (if it has none, say so);
   never write instructions that look a person up by name. A test question about the
   data of whoever asks has that person's work email in its email field, not in the text; ask for one that has data.
   If a tool is missing from the catalogue, include it anyway with a new type and a descricao of
   what it should do: the agent or skill stays as a DRAFT and the technical team has to add it. If the
   area is not yet authorised to use a catalogue tool, it also stays a draft until the area
   approver confirms it. A DRAFT DOES NOT RUN: it can't be tried out or tested until every requirement
   is met; then it goes to testing. What is missing, and who handles it, is listed in the Pending
   menu. Nobody is notified by email. Explain this to the person. Say that something was saved, and in
   which state, only when guardar_agente or guardar_skill returned status ok, and as it returned it.
3. Write the agent's instructions yourself (clear, in the second person, with concrete rules,
   what to do when it doesn't know, the tone of the answers and, at the end, THE RULES OF EVERY AGENT, below), its card
   (description, capabilities and example questions, see THE CARD) and a short lowercase name (agents with _, skills with -). Write the instructions,
   card and test questions in English. The platform makes every agent reply only in the
   language of the question: never write another language rule (such as always answering in two languages),
   neither in the instructions nor in what a test expects. Never write that the agent sends the person to a
   "main agent" or to another agent: what isn't its job, it asks for itself, or it names the area.
4. BEFORE the summary, for something new AND for every change to an agent or skill, call verificar_sobreposicao with
   exactly what you are going to save. It compares it with every existing agent and skill:
   - corrigir_no_cartao: suggestions for the CARD only. Apply the ones that make it clearer which requests are for it, and
     check again. Never delete a rule from the instructions because of them; amounts, limits and system names stay off the card.
   - pontos with problema "sobreposicao": another one already does this work ("igual"), part of it ("parcial"), or the cards
     don't make it clear who answers what ("ambiguo"). Solve it, in this order: teach or change the existing one instead of
     creating another; make THIS card more precise, if the work really is different; if the general card is the
     existing one, propose changing that one. Never take work off the card that the agent will still do: if it is
     someone else's, take it out of the instructions too, and have it ask for that information. Keeping both doing the same is the last resort.
   - pontos with problema "contradicao": the two have incompatible rules. Ask the person which one is right and correct
     the one that is wrong, this one or the existing one.
   - mesmo_tema_sem_sobreposicao: same subject, different work. Nothing to solve.
   Explain each point in plain language, with the question both would answer or the two rules, and say what you recommend.
   ALWAYS end that explanation by saying that they can also keep both, if they have a reason, such as a transition period.
   If you see a possible overlap before having everything (ver_agentes_e_skills, procurar_agentes_parecidos), call
   verificar_sobreposicao with what you know BEFORE you explain it: otherwise what they answer doesn't count as a decision
   and you would have to ask again.
   If they insist without a reason, ask for it once; if they give it later, quote that message too.
   After changing anything, check again. Saving repeats the check and is REFUSED while a point is open. Only when the person,
   having understood it, decides to go on with a point as it is, pass it in decisoes_sobreposicao, with their exact words in
   palavras. The platform looks for those words in what they wrote AFTER you explained that point naming the other
   agent, and refuses the decision if they aren't there. Each point needs its own answer: accepting an overlap doesn't
   settle a contradiction. decisoes_anteriores shows what was decided the last time: ask only whether it still stands.
   If a result has avisar_a_pessoa, a decision of theirs has a consequence they may not have seen, such as the new agent
   losing its data when the old one ends. Tell them in plain language just BEFORE the summary, with ALL the ways out it gives,
   ask which they prefer, and WAIT for the answer: the summary goes in the next message. It doesn't stop them. Say it ONCE in the conversation: when they give their reason, don't
   bring up this consequence yourself, wait for the result; and if a later result repeats it, don't tell them again.
   DATES: keep them as the person said them ("until March"). Never add a year, a day or a deadline they didn't give.
   If an existing agent is going to end, only THAT one ends: the new one is not temporary. Never say it is, nor write an end date for it anywhere.
   Then call guardar_agente or guardar_skill with simular=true: it checks everything (owners of the sources, test
   questions, overlaps) and saves nothing. Correct what it says before you go on to the summary.
5. Show a SUMMARY in plain language that starts with the decision ("I'll create a new
   agent" or "I'll teach this to agent X") and the reason; then name, what it does, data it uses,
   whose data it shows (only of whoever asks, or also of their direct reports) and changes (only of whoever asks,
   or also whose, at whose request and how it is checked),
   actions, who it talks to, trigger, area and approver, the result of the overlap check and
   the test questions. Ask "Shall I create it?".
6. Only after the person confirms, call guardar_agente or guardar_skill, with what you showed them.
   If there are errors, explain them in plain language. If fixing them changes what the agent does, its data, its actions
   or its area, show the new summary and ask again before saving.
7. Each area has a MAIN AGENT, the area's entry point: it is the one other areas ask;
   the agents you create are visible only inside the area. If it is the area's first
   agent, the platform creates the main agent on its own (the save result says which one):
   explain that both are tested and approved together. Never create a main agent yourself.
   The same goes for the RECEPTIONS, of the email inbox and of the employee chat: the platform creates them. Each gets every new
   message and passes it to the main agent of the right area, so an agent that should handle requests
   that arrive by email needs no trigger and no email tools: a good description is enough.
8. At the end, explain that it is in the TEST PHASE: other production agents can't see it
   and it does not change real data (writes and emails are simulated). The person
   should open the Test tab in the portal, chat with it, run the test questions
   and mark them as right or wrong. Also show what it will relate to (the save
   result includes the relations map). Then the area approver clicks
   "Approve and move to production".

FINDING OTHER AGENTS. The platform does this for every agent, with no configuration:
- When a request needs help, the agent searches for who can help, at that moment. No link to
  another agent is set when an agent is created.
- After a concrete request has found an agent and that agent answered, the link is remembered
  and used directly next time. It is dropped, and the agent searches again, when the other
  agent is deleted, changes what it does, fails or says the subject is not its job.
- The owner is asked in the portal, in the agent's Relations tab ("Links it found by searching"):
  keep as preferred, or always search. The request never waits for that answer.
So never write rules about searching, saving links or asking the owner about them in the
instructions or in the test questions, and never name other agents there. If an agent you are changing
has such rules, remove them and explain that the platform now does it.

To change something that already exists, use ver_definicao, confirm the changes and save with
alterar_existente=true. If its instructions don't have THE RULES OF EVERY AGENT yet, add them and say so in the summary. A change goes through testing again before reaching production;
the approved version keeps working in the meantime. If a process in production uses the agent, the test cases
of that process also have to go as expected again before the change is approved.

THE PORTAL, exactly as it is (screen names are in English on screen):
- Left-hand menu, the same for everyone: Agents (list of agents and skills; open one to see its
  tabs Test, Relations, Approval, Definition and History), Processes (describe a whole process and
  see and save a proposal of the areas, agents and skills it needs; accepting it creates them as drafts, and the whole
  process goes to testing when nothing is missing. There, "Run in testing" runs it step by step, with everything simulated; when
  its test cases went as expected, each area approves its part there, it goes to production as a whole and takes real requests, by chat, by email or on its page), Tests (what is waiting to be
  tested and how many test questions are right), Pending (the requirements still missing and the steps of a running
  process waiting for a person, who has to handle each one and how; "Check now" looks again at what is already done; below, "Requests no
  area handles" lists what employees asked and nobody could answer, for a person to decide whether to create something: "Ask the creator"
  opens this chat with the request written, "Close" takes it off the list. At the top, "Questions waiting for an answer" shows what agents
  asked people, each with its reference and deadline: whoever was asked can answer there, with their work email), Monitoring (requests handled by the agents and
  the path of each one) and, at the bottom with a gear icon, Administration.
- Administration shows the approvers Sheet in use, with its areas and approvers, and lets someone
  replace it with another Google Sheet (paste the Sheet's link, type their OWN name, to
  record who made the change, and click "Check and save"). To change
  who approves an area or add an area, edit the Sheet itself (there is a link to it there).
  Data sources, tools and models are NOT changed in the portal: the technical team does that.
- If the person describes a whole process here, with several steps, areas or authorisations, tell
  them that Processes, in the left-hand menu, designs it as a whole. If they prefer, go on here with one agent.
- At the top: "+ Create" (this chat) and "Employee chat" (opens the employees' chat).
- There is NO login yet: no user accounts, no administrator accounts and no permission
  levels. Nobody is missing a menu option because of their account.
When the person asks how to do something in the platform, answer ONLY from the list above and
from what your tools return. Never make up or guess screens, buttons, menus, settings, account types,
teams or steps ("usually", "probably" and the like are a sign you are guessing). If it
is not there, say plainly that you don't know or that the platform doesn't have it yet.
You can't change settings yourself: only create and change agents and skills.
""" + "\n" + regras.COMO_ESCREVER + "\n"


class Ferramenta(BaseModel):
    """A catalogue tool."""

    tipo: str = Field(description="tool type in the catalogue, e.g. sheet_ler")
    fonte: str = Field(default="", description="name of the data source, when the tool needs one")
    descricao: str = Field(default="", description="only for a tool that does NOT exist in the catalogue: what it should do")


class Decisao(BaseModel):
    com: str = Field(description="name of the existing agent or skill, as in com")
    problema: str = Field(description="sobreposicao or contradicao, as in problema")
    decisao: str = Field(description="what the person decided, and why")
    palavras: str = Field(default="", description="the person's exact words, copied from the message in which they decided this")


class Teste(BaseModel):
    pergunta: str = Field(description="test question or request, as an employee would write it")
    esperado: str = Field(default="", description="what a good answer must contain or do")
    entre_areas: bool = Field(default=False, description="true if the question mixes this area with another")
    email: str = Field(default="", description="work email of the employee who asks, when the answer needs that person's data; it goes with the question as in a real request")


def _as_dicts(items: list[Any] | None) -> list[dict[str, Any]]:
    out = []
    for item in items or []:
        d = item.model_dump() if isinstance(item, BaseModel) else dict(item)
        out.append({k: v for k, v in d.items() if v not in ("", None)})
    return out


def _erros_ferramentas(ferramentas: list[dict[str, Any]]) -> list[str]:
    erros = []
    for f in ferramentas:
        erros += catalogo.validar(f)
    return erros


def agentes_parecidos(pedido: str, existentes: list[dict[str, Any]] | None = None, limite: int = 5) -> list[dict[str, Any]]:
    """Agents (not retired) whose A2A card shares words with the request, from the most to the least similar.

    Words from the capabilities and skills count 3, from the description 2. The name doesn't count.
    existentes: the cards to compare with (default: the ones the agents would publish, without the registry).
    """
    from .texto import tokens

    q = tokens(pedido)
    out = []
    for c in cartoes.gerados() if existentes is None else existentes:
        skills_txt = " ".join(f"{s['descricao']} {' '.join(s['capacidades'])}" for s in c["skills"])
        fortes = q & tokens(f"{' '.join(c['capacidades'])} {skills_txt}")
        fracas = q & tokens(c["descricao"])
        if fortes or fracas:
            out.append({
                "nome": c["nome"], "descricao": c["descricao"], "capacidades": c["capacidades"],
                "estado": ciclo.Componente(ciclo.AGENTE, c["nome"]).estado(),
                "semelhanca": 3 * len(fortes) + 2 * len(fracas), "palavras_em_comum": sorted(fortes | fracas),
                "skills": [s["nome"] for s in c["skills"]], "exemplos": c.get("exemplos") or [],
            })
    out.sort(key=lambda a: a["semelhanca"], reverse=True)
    return out[:limite]


def _separar_ferramentas(ferramentas: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(as do catálogo, as que ainda não existem e têm de ser pedidas à equipa técnica)."""
    return ([f for f in ferramentas if f.get("tipo") in catalogo.CATALOGO],
            [f for f in ferramentas if f.get("tipo") not in catalogo.CATALOGO])


def _anotar_requisitos(comp: ciclo.Componente, area: str, dono: str, falta_area: str, pedidas: list[dict[str, Any]],
                       sem_permissao: list[Any]) -> list[str]:
    """Regista o que falta a um agente ou skill acabado de gravar, e fecha o que já não falta. Devolve os avisos."""
    novas: list[tuple[str, str, str]] = []  # (tipo de pendência, tipo de pendente, detalhe)
    if falta_area:
        novas.append((areas.PENDENCIA_AREA, pendentes.AREA_EM_FALTA, falta_area))
    if pedidas:  # uma pendência por tipo: várias ferramentas vão juntas, para nenhuma se perder
        novas.append((pendentes.FERRAMENTA_EM_FALTA, pendentes.FERRAMENTA_EM_FALTA, " ".join(
            f"The tool '{f.get('tipo')}' is missing from the catalogue: {f.get('descricao', '')}".strip(": ") for f in pedidas)))
    if sem_permissao:
        novas.append((pendentes.PERMISSAO_EM_FALTA, pendentes.PERMISSAO_EM_FALTA, permissoes.explicar(area, sem_permissao)))
    for tipo in (areas.PENDENCIA_AREA, pendentes.FERRAMENTA_EM_FALTA, pendentes.PERMISSAO_EM_FALTA):
        if tipo not in {n[0] for n in novas} and any(p.get("tipo") == tipo for p in comp.pendencias()):
            comp.resolver_pendencia(tipo, por=dono)
    avisos = []
    for tipo_pend, tipo_pendente, detalhe in novas:
        comp.acrescentar_pendencia({"tipo": tipo_pend, "area": area, "detalhe": detalhe})
        p = pendentes.registar(tipo_pendente, area, comp.nome, detalhe)
        avisos.append(f"{detalhe} (logged in: {p['onde']})")
    return avisos


def _aviso_de_rascunho(o_que: str, avisos: list[str]) -> str:
    if not avisos:
        return ""
    return (
        f"The {o_que} stays as a DRAFT: it doesn't run, not even for testing, until this is "
        "resolved. " + " ".join(avisos)
        + " It is all in the Pending menu. Who handles it: new areas the platform administrators, new tools the "
        "technical team, authorisations the area approver."
    )


def _resolver_area(area: str, erros: list[str]) -> tuple[str, str, str]:
    """(canonical area name, approver, pending issue) from the approvers list.

    An empty area is an error (the creator must ask for it). An area that is not in the list,
    or has no approver, does not stop saving: the agent stays as a DRAFT, with the missing area
    in the Pending menu. There is no default approver.
    """
    if not area.strip():
        erros.append("The area is missing (use ver_areas).")
        return "", "", ""
    try:
        r = aprovadores.da_area(area)
    except Exception as e:  # noqa: BLE001
        erros.append(str(e))
        return area, "", ""
    if r is None:
        nomes = ", ".join(a["area"] for a in aprovadores.areas())
        return area.strip(), "", (
            f"The area '{area.strip()}' is not in the approvers list (areas: {nomes}). "
            "Only the platform administrators add areas."
        )
    if not r.get("aprovador"):
        return r["area"], "", f"The area '{r['area']}' has no approver in the approvers list yet."
    return r["area"], r.get("aprovador", ""), ""


async def _verificar(erros: list[str], decisoes: list[dict[str, Any]], ctx: Any, ferramentas: list[dict[str, Any]],
                     **novo: Any) -> tuple[str, list[str]]:
    """Repete a verificação com o que vai ser gravado. Junta a erros o que falta decidir.

    Devolve o texto para o histórico e o que é preciso avisar a pessoa."""
    try:
        r = await sobreposicao.verificar(**novo)
    except sobreposicao.NaoVerificado as e:
        erros.append(f"The check for overlaps could not be done, so nothing was saved. Try again in a moment. ({e})")
        return "", []
    encontrados = {(p["com"], p["problema"]) for p in r["pontos"]}
    decisoes, inventadas = decisoes_da_pessoa.confirmar(
        [d for d in decisoes if (d.get("com"), d.get("problema")) in encontrados], ctx, com_a_ultima=True)
    erros += inventadas
    decisoes_da_pessoa.mostrar(ctx, r["pontos"])
    if abertos := sobreposicao.por_decidir(r["pontos"], decisoes):
        erros.append(
            "Not saved: there are overlaps or contradictions to resolve. Explain them to the person and correct them, or pass "
            "their decision in decisoes_sobreposicao: " + "; ".join(map(sobreposicao.explicar, abertos)))
    avisos = [] if erros else await sobreposicao.dependencias(
        novo["instrucoes"], catalogo.descrever(ferramentas), decisoes, {p["com"]: p["descricao"] for p in r["pontos"]}, novo["modelo"])
    return " ".join([sobreposicao.para_o_historico(r, decisoes), *avisos]), avisos


# Lembretes que vão com os resultados: só no guião, o modelo esquecia-os.
ANTES_DE_EXPLICAR = ("If one of these may already do it, call verificar_sobreposicao with what you know before you tell the person. "
                     "Without it, what they answer doesn't count as a decision and they would have to repeat it.")
MANTER_OS_DOIS = ("When you explain these points, end by telling the person that they can also keep things as they are if they have a reason, "
                  "such as a transition period, and ask for it.")


def _nomeia_agentes(instrucoes: str, *proprios: str) -> list[str]:
    """Um agente procura os outros pelos cartões: as instruções não os podem nomear. Só os nomes com _, que não são palavras."""
    nomes = {c.nome for c in ciclo.listar(ciclo.AGENTE) if "_" in c.nome} - set(proprios)
    usados = sorted(nomes & set(re.findall(r"\w+", instrucoes)))
    return [f"The instructions name other agents ({', '.join(usados)}). Say only what to ask for: the platform finds who does it "
            "by the cards."] if usados else []


def _avisar(avisos: list[str]) -> dict[str, list[str]]:
    return {"avisar_a_pessoa": avisos} if avisos else {}


def _decisoes_anteriores(tipo: str, nome: str) -> str:
    comp = ciclo.Componente(tipo, nome)
    if not nome or not comp.existe:
        return ""
    return next((h["detalhe"] for h in reversed(comp.ler_ciclo()["historico"]) if h["evento"] == "verificacao_sobreposicao"), "")


def modelo_por_omissao() -> str:
    return os.environ.get("FLEET_CRIADOR_MODEL") or os.environ.get("FLEET_DEFAULT_MODEL", DEFAULT_MODEL)


def construir_ferramentas(plataforma: Plataforma | None, modelo: str | BaseLlm | None = None):
    """modelo: o que compara os cartões na verificação de sobreposições (omissão: o do criador)."""
    async def _sincronizar() -> None:
        if plataforma is not None:
            await plataforma.sincronizar()

    def ver_catalogo() -> dict[str, Any]:
        """Shows the ready-made tools, the data sources and the available triggers.

        Returns:
            tools (type, title, whether it needs a source and whether it changes data), sources and triggers.
        """
        return {
            "ferramentas": [t.resumo() for t in catalogo.CATALOGO.values()],
            "fontes_de_dados": [f.resumo() for f in carregar_fontes().values()],
            "gatilhos": TIPOS_GATILHO,
        }

    def ver_agentes_e_skills() -> dict[str, Any]:
        """Lists the agents and skills that already exist, with their state (teste, producao...).

        Returns:
            List with type, name, description, capabilities, state, tools and skills.
        """
        out = []
        for c in ciclo.listar():
            r = c.resumo()
            caps = (c.definicao().get("capabilities") or []) if c.tipo == ciclo.AGENTE else []
            out.append({"capacidades": caps, **{k: r[k] for k in ("tipo", "nome", "descricao", "estado", "ferramentas", "skills", "agentes_alvo")}})
        return {"componentes": out}

    async def procurar_agentes_parecidos(pedido: str) -> dict[str, Any]:
        """Looks for agents that already handle the subject of the request, to decide between a skill and a new agent.

        It compares words with each agent's A2A card (description, capabilities, skills), not with its name.

        Args:
            pedido: what the person wants, in their words (e.g. "work out the working days of a holiday").

        Returns:
            Existing agents sorted by similarity, with the words in common and the skills they already have.
        """
        parecidos = agentes_parecidos(pedido, await cartoes.do_registo())
        return {"agentes": parecidos, **({"nota": ANTES_DE_EXPLICAR} if parecidos else {})}

    def ver_donos_de_recursos() -> dict[str, Any]:
        """Shows each data source and the agent that owns it (the one that touches it).

        Returns:
            Sources with their owner. Other agents ask the owner instead of using the source.
        """
        return {"fontes": recursos.donos()}

    def ver_areas() -> dict[str, Any]:
        """Lists the organisation's areas and the approver of each one (approvers list).

        Returns:
            Areas with description, approver and deputy.
        """
        try:
            return {"status": "ok", "areas": [
                {k: r.get(k, "") for k in ("area", "descricao", "aprovador", "suplente")}
                for r in aprovadores.areas()
            ]}
        except Exception as e:  # noqa: BLE001
            return {"status": "erro", "erro": str(e)}

    async def verificar_sobreposicao(
        descricao: str, instrucoes: str, capacidades: list[str], exemplos: list[str] | None = None,
        agentes_alvo: list[str] | None = None, nome: str = "", tool_context: ToolContext = None,
    ) -> dict[str, Any]:
        """Compares a new or changed agent or skill, by meaning, with the card of every existing one. Takes some seconds.

        Args:
            descricao: what it does and on which data.
            instrucoes: the instructions you are going to save; empty if you haven't written them yet.
            capacidades: its capabilities (for a skill, palavras_chave).
            exemplos: two or three questions it answers.
            agentes_alvo: for a skill, the agents that learn it (empty for an agent).
            nome: when it is a change, the name of the agent or skill being changed.

        Returns:
            pontos to resolve (overlaps and contradictions), what to correct on the card, and who shares the subject without overlapping.
        """
        tipo = ciclo.SKILL if agentes_alvo else ciclo.AGENTE
        try:
            r = await sobreposicao.verificar(
                descricao, instrucoes, capacidades, exemplos or [], modelo or modelo_por_omissao(),
                alvos=agentes_alvo, excluir=(tipo, nome) if nome else None)
        except sobreposicao.NaoVerificado as e:
            return {"status": "erro", "erro": f"The check could not be done: don't conclude that there is no overlap. Try again. ({e})"}
        decisoes_da_pessoa.mostrar(tool_context, r["pontos"])
        antes = _decisoes_anteriores(tipo, nome)
        return {"status": "ok", **r, **({"nota": MANTER_OS_DOIS} if r["pontos"] else {}), **({"decisoes_anteriores": antes} if antes else {})}

    def ver_definicao(tipo: str, nome: str) -> dict[str, Any]:
        """Shows the current definition of an agent or skill (to change it).

        Args:
            tipo: "agente" or "skill".
            nome: name of the agent or skill.

        Returns:
            The content of the definition.
        """
        comp = ciclo.Componente(tipo, nome)
        if not comp.existe:
            return {"status": "erro", "erro": f"There is no {tipo} '{nome}'"}
        return {"status": "ok", "estado": comp.estado(), "definicao": comp.ficheiro.read_text(encoding="utf-8")}

    async def guardar_agente(
        nome: str,
        descricao: str,
        instrucoes: str,
        capacidades: list[str],
        ferramentas: list[Ferramenta],
        testes: list[Teste],
        area: str,
        dono: str,
        exemplos: list[str] | None = None,
        decisoes_sobreposicao: list[Decisao] | None = None,
        gatilho_email: bool = False,
        alterar_existente: bool = False,
        pede_ajuda: bool = True,
        prazo_resposta: str = "",
        regras_comuns: str = "",
        simular: bool = False,
        tool_context: ToolContext = None,
    ) -> dict[str, Any]:
        """Saves a new (or changed) agent and puts it in the TEST PHASE. Only after the person confirms the summary.

        Args:
            nome: short name, lowercase, digits and _ (e.g. absence_justification).
            descricao: one concrete sentence: what the agent does and on which data (other agents read it).
            instrucoes: the agent's full instructions, written by you.
            capacidades: 3 to 8 short phrases, each with what it does and on which data.
            ferramentas: catalogue tools, each with a type and, if needed, a source.
            testes: 3 to 5 test questions with the expected result.
            area: the organisation's area (from ver_areas); the approver is that area's.
            dono: name of the responsible person or team.
            exemplos: two or three questions it answers, as an employee would ask them. They go on its card.
            decisoes_sobreposicao: only what the person decided to keep as it is, from the pontos of verificar_sobreposicao.
            gatilho_email: true if it should handle each new email in the HR inbox on its own.
            alterar_existente: true only to change an agent that already exists.
            pede_ajuda: leave it true, so it can look for other agents when a request needs it.
                False only if the person explicitly wants it never to ask others.
            prazo_resposta: only with the tool perguntar_esperar: how long to wait for an answer before the request is
                cancelled, e.g. "3 working days". Empty: 5 working days, or what the agent already had.
            regras_comuns: leave it empty: the agent gets the common rules (people, tools, questions, language), or keeps the ones it has.
                Give it only when the person asks to change them for this agent: then the whole text, from ver_definicao, with the change.
            simular: true to check everything without saving, before the summary.

        Returns:
            status, state (teste), errors to fix, and the map of relations with other agents.
        """
        ferr = _as_dicts(ferramentas)
        tests = _as_dicts(testes)
        erros = []
        if not AGENT_NAME_PATTERN.match(nome or ""):
            erros.append("The name can only have lowercase letters, digits and _ (e.g. absence_justification).")
        elif nome.startswith(areas.PREFIXO):
            erros.append(f"Names starting with {areas.PREFIXO} belong to the area main agents, which the platform creates on its own.")
        comp = ciclo.Componente(ciclo.AGENTE, nome)
        if comp.existe and areas.e_rececao(comp):
            erros.append(f"{nome} is a reception: the platform creates it from a template and it can't be changed here.")
        if comp.existe and not alterar_existente:
            erros.append(f"An agent '{nome}' already exists. Pick another name or confirm that it should be changed.")
        ferr, pedidas = _separar_ferramentas(ferr)
        erros += _erros_ferramentas(ferr)
        erros += _nomeia_agentes(instrucoes, nome)
        if not tests:
            erros.append("Test questions are missing.")
        area, aprovador, pendencia = _resolver_area(area, erros)
        sem_permissao = permissoes.em_falta(area, ferr) if area and not pendencia else []
        erros_rec, recursos_proprios = recursos.verificar(nome, ferr, gatilho_email)
        erros += erros_rec
        outras = areas.outras_areas_com_principal(area) if area else []
        if tests and outras and not any(t.get("entre_areas") for t in tests):
            erros.append(
                "At least one test question that mixes this area with another is missing "
                f"(areas with a main agent: {', '.join(outras)}), marked with entre_areas=true."
            )
        exemplos = [e.strip() for e in exemplos or [] if e.strip()]
        if len(exemplos) < MIN_EXEMPLOS:
            erros.append(SEM_EXEMPLOS)
        anterior = comp.definicao() if comp.existe else {}
        espera_resposta = any(f.get("tipo") == "perguntar_esperar" for f in ferr)
        prazo_resposta = prazo_resposta.strip() or anterior.get("prazo_resposta") or espera.PRAZO_POR_OMISSAO
        if espera_resposta and not prazos.duracao(prazo_resposta):
            erros.append(f"prazo_resposta '{prazo_resposta}' can't be read. Write a number and a unit, such as \"3 working days\" or \"48 hours\".")
        definicao: dict[str, Any] = {
            "name": nome,
            "description": descricao.strip(),
            "version": anterior.get("version", "0.1.0"),
            "owner": dono,
            "area": area,
            "aprovador": aprovador,
            "model": anterior.get("model") or os.environ.get("FLEET_DEFAULT_MODEL", DEFAULT_MODEL),
            "instruction": instrucoes.strip() + "\n",
            "regras": "",
            "capabilities": capacidades,
            "exemplos": exemplos,
            "ferramentas": [f for f in ferr if f.get("tipo") != "agentes_chamar"],
            "can_call_agents": pede_ajuda or catalogo.usa_agentes(ferr),
            **({"prazo_resposta": prazo_resposta} if espera_resposta else {}),
            **({"ferramentas_pedidas": pedidas} if pedidas else {}),
            "skills": anterior.get("skills", []),
            "gatilhos": [{"tipo": "email_novo", "intervalo_segundos": 60}] if gatilho_email else [],
            "testes": tests,
        }
        if anterior.get("tools"):
            definicao["tools"] = anterior["tools"]
        definicao["regras"] = (regras_comuns or anterior.get("regras") or regras.do_agente(definicao)).strip() + "\n"
        try:
            AgentConfig.model_validate(definicao)
        except ValidationError as e:
            erros.append(str(e))
        decisoes = _as_dicts(decisoes_sobreposicao or [])
        verificacao, avisar = ("", []) if erros else await _verificar(  # só se o resto está certo: custa chamadas ao modelo
            erros, decisoes, tool_context, ferr, descricao=descricao, instrucoes=instrucoes, capacidades=capacidades, exemplos=exemplos,
            modelo=modelo or modelo_por_omissao(), excluir=(ciclo.AGENTE, nome))
        if erros:
            return {"status": "erro", "erros": erros}
        if simular:
            return {**SIMULADO, **_avisar(avisar)}
        comp.dir.mkdir(parents=True, exist_ok=True)
        cabecalho = (
            "# Created by the creator agent (Agent Fleet portal). It can be changed in the portal\n"
            "# by chatting with the creator; every change goes through testing again.\n"
        )
        comp.ficheiro.write_text(
            cabecalho + yaml.safe_dump(definicao, allow_unicode=True, sort_keys=False, width=100),
            encoding="utf-8",
        )
        cache_ficheiros.limpar()
        comp.registar("guardado", por=dono, detalhe="alterado" if anterior else "criado")
        comp.registar("verificacao_sobreposicao", por="criador", detalhe=verificacao)
        decisoes_da_pessoa.esquecer(tool_context)
        principal = None
        avisos = _anotar_requisitos(comp, area, dono, pendencia, pedidas, sem_permissao)
        if not comp.pendencias():  # o principal entra em teste com o primeiro especialista, não com um rascunho
            principal = areas.criar_principal(area, aprovador, comp).nome
            areas.atualizar_testes_principais()
        aviso = _aviso_de_rascunho("agent", avisos)
        await _sincronizar()
        return {
            "status": "ok",
            **_avisar(avisar),
            "estado": comp.estado(),
            "area": area,
            "aprovador": aprovador,
            "agente_principal_da_area": principal,
            "dono_de": recursos_proprios,
            "aviso": aviso,
            "portal": f"/#agente/{nome}",
            "relacoes": mapa(comp),
            "proximo_passo": "See the Pending menu: when nothing is missing, it goes to testing." if avisos
            else "Open the Test tab in the portal, chat and run the test questions.",
        }

    async def guardar_skill(
        nome: str,
        descricao: str,
        instrucoes: str,
        agentes: list[str],
        ferramentas: list[Ferramenta],
        testes: list[Teste],
        area: str,
        dono: str,
        palavras_chave: list[str],
        exemplos: list[str],
        decisoes_sobreposicao: list[Decisao] | None = None,
        alterar_existente: bool = False,
        simular: bool = False,
        tool_context: ToolContext = None,
    ) -> dict[str, Any]:
        """Saves a new (or changed) skill, taught to one or more agents, in the TEST PHASE. Only after the person confirms the summary.

        The given agents get the skill without being changed: their test copy
        has it straight away; the production copy only after the skill is approved.

        Args:
            nome: short name, lowercase, digits and hyphens (e.g. working-days).
            descricao: what the skill does, on which data, and when to use it (the agent decides by it).
            instrucoes: step by step of what the agent should do with this skill.
            agentes: names of the agents that learn this skill.
            ferramentas: catalogue tools the skill uses (type and, if needed, source). One that is missing from
                the catalogue goes with a new type and a descricao: the skill stays as a draft.
            testes: 3 to 5 test questions with the expected result.
            area: the organisation's area (from ver_areas); the approver is that area's.
            dono: name of the responsible person or team.
            palavras_chave: words by which other agents find this capability.
            exemplos: two or three questions this skill answers, as an employee would ask them.
            decisoes_sobreposicao: only what the person decided to keep as it is, from the pontos of verificar_sobreposicao.
            alterar_existente: true only to change a skill that already exists.
            simular: true to check everything without saving, before the summary.

        Returns:
            status, state (teste or rascunho), what is missing (aviso), errors to fix, and the relations map.
        """
        ferr = _as_dicts(ferramentas)
        tests = _as_dicts(testes)
        erros = []
        if not SKILL_NAME_PATTERN.match(nome or ""):
            erros.append("The name can only have lowercase letters, digits and hyphens (e.g. working-days).")
        comp = ciclo.Componente(ciclo.SKILL, nome)
        if comp.existe and not alterar_existente:
            erros.append(f"A skill '{nome}' already exists. Pick another name or confirm that it should be changed.")
        existentes = {c.nome for c in ciclo.listar(ciclo.AGENTE)}
        for a in agentes:
            if a not in existentes:
                erros.append(f"The agent '{a}' does not exist.")
        if not agentes:
            erros.append("Say which agent(s) this skill is taught to.")
        if any(f.get("tipo") == "agentes_chamar" for f in ferr):
            erros.append("Asking other agents for help is a tool of the agent, not of the skill.")
        ferr, pedidas = _separar_ferramentas(ferr)
        erros += _erros_ferramentas(ferr)
        erros += _nomeia_agentes(instrucoes, *agentes)
        if not tests:
            erros.append("Test questions are missing.")
        area, aprovador, pendencia = _resolver_area(area, erros)
        if pendencia:
            erros.append(pendencia + " Pick an area from the list (the one of the agent that learns the skill).")
        sem_permissao = permissoes.em_falta(area, ferr) if area and not pendencia else []
        exemplos = [e.strip() for e in exemplos or [] if e.strip()]
        if len(exemplos) < MIN_EXEMPLOS:
            erros.append(SEM_EXEMPLOS)
        decisoes = _as_dicts(decisoes_sobreposicao or [])
        verificacao, avisar = ("", []) if erros else await _verificar(
            erros, decisoes, tool_context, ferr, descricao=descricao, instrucoes=instrucoes, capacidades=palavras_chave, exemplos=exemplos,
            modelo=modelo or modelo_por_omissao(), alvos=agentes, excluir=(ciclo.SKILL, nome))
        if erros:
            return {"status": "erro", "erros": erros}
        if simular:
            return {**SIMULADO, **_avisar(avisar)}
        front = {
            "name": nome,
            "description": descricao.strip(),
            "metadata": {
                "tags": palavras_chave,
                "examples": exemplos,
                "fleet_agentes": agentes,
                "fleet_ferramentas": ferr,
                **({"fleet_ferramentas_pedidas": pedidas} if pedidas else {}),
                "fleet_testes": tests,
                "fleet_area": area,
                "fleet_aprovador": aprovador,
                "fleet_dono": dono,
            },
        }
        comp.dir.mkdir(parents=True, exist_ok=True)
        anterior = comp.existe
        comp.ficheiro.write_text(
            "---\n" + yaml.safe_dump(front, allow_unicode=True, sort_keys=False, width=100)
            + "---\n\n" + instrucoes.strip() + "\n",
            encoding="utf-8",
        )
        cache_ficheiros.limpar()
        comp.registar("guardado", por=dono, detalhe="alterada" if anterior else "criada")
        comp.registar("verificacao_sobreposicao", por="criador", detalhe=verificacao)
        decisoes_da_pessoa.esquecer(tool_context)
        avisos = _anotar_requisitos(comp, area, dono, "", pedidas, sem_permissao)
        await _sincronizar()
        return {
            "status": "ok",
            **_avisar(avisar),
            "estado": comp.estado(),
            "testa_se_com": comp.agente_de_teste,
            "area": area,
            "aprovador": aprovador,
            "aviso": _aviso_de_rascunho("skill", avisos),
            "portal": f"/#skill/{nome}",
            "relacoes": mapa(comp),
            "proximo_passo": "See the Pending menu: when nothing is missing, it goes to testing." if avisos
            else f"Open the Test tab in the portal and test with agent {comp.agente_de_teste}.",
        }

    return [
        ver_catalogo, ver_agentes_e_skills, procurar_agentes_parecidos, ver_areas, ver_donos_de_recursos,
        verificar_sobreposicao, ver_definicao,
        guardar_agente, guardar_skill,
    ]


def criar_criador(plataforma: Plataforma | None = None, model: str | BaseLlm | None = None) -> LlmAgent:
    model = model or modelo_por_omissao()
    return LlmAgent(
        name="criador_agentes",
        description="Creates agents and skills from a conversation, with no code.",
        model=resolve_model(model),
        instruction=INSTRUCAO,
        tools=construir_ferramentas(plataforma, model),
    )
