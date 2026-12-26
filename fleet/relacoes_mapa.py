"""Mapa de relações de um agente ou skill, mostrado na fase de teste.

Junta três tipos de ligação:
  - declaradas: skills que o agente usa, agentes que aprendem a skill, fontes de dados;
  - prováveis: agentes que ele deve chamar (capacidades deles que aparecem nas suas
    instruções) e agentes que o devem chamar (as capacidades dele aparecem nas
    instruções de agentes que pedem ajuda a outros);
  - observadas: chamadas reais entre agentes feitas durante os testes. As que não estão
    aprovadas foram descobertas por pesquisa: ficam "por aprovar" até o
    aprovador da área do agente chamado (o dono) as aceitar.
"""

from __future__ import annotations

from typing import Any

from . import caminhos, catalogo, ciclo, relacoes
from .texto import tokens


def _instrucoes(c: ciclo.Componente) -> str:
    d = c.definicao()
    return f"{d.get('instruction', '')} {d.get('instrucoes', '')} {d.get('description', '')}"


def _capacidades(c: ciclo.Componente) -> set[str]:
    d = c.definicao()
    caps = " ".join(d.get("capabilities") or []) + " " + " ".join((d.get("metadata") or {}).get("tags") or [])
    return tokens(caps) | tokens(c.nome.replace("_", " ").replace("-", " "))


def _chama_agentes(c: ciclo.Componente) -> bool:
    d = c.definicao()
    return bool(d.get("can_call_agents")) or catalogo.usa_agentes(d.get("ferramentas") or [])


def _altera(ferramentas: list[dict[str, Any]], fonte: str) -> bool:
    return any(
        f.get("fonte") == fonte and catalogo.CATALOGO.get(f.get("tipo", "")) and catalogo.CATALOGO[f["tipo"]].altera
        for f in ferramentas
    )


def _ferramentas_totais(c: ciclo.Componente) -> list[dict[str, Any]]:
    ferr = list(c.ferramentas)
    for s in c.skills_ligadas():
        sc = ciclo.Componente(ciclo.SKILL, s)
        if sc.existe:
            ferr += sc.ferramentas
    return ferr


def _texto_para_procurar(c: ciclo.Componente) -> set[str]:
    """Palavras do texto de um agente que chama outros, sem as do nome da sua área
    (num principal, "Férias e ausências" está em todo o lado e ligava-o a tudo o que fala de férias)."""
    texto = tokens(_instrucoes(c))
    return texto - tokens(c.area) if c.area else texto


def _destino_visivel(de: ciclo.Componente, alvo: ciclo.Componente) -> ciclo.Componente | None:
    """A quem `de` pede de facto ajuda para chegar a `alvo`: o próprio alvo se o vê
    (principal, mesma área, ou sem área); senão o principal da área do alvo; None se não há."""
    from . import areas

    if not alvo.area or areas.e_principal(alvo) or not de.area or areas.mesma_area(de.area, alvo.area):
        return alvo
    p = areas.principal_da_area(alvo.area)
    return p if p is not None and p != de else None


def _ligacao_natural(de: str, alvo: ciclo.Componente) -> bool:
    """Ligações que não precisam de aprovação: a um agente principal (é a porta da área),
    e do principal de uma área aos especialistas dela."""
    from . import areas

    if not alvo.existe or areas.e_principal(alvo):
        return True
    origem = ciclo.Componente(ciclo.AGENTE, de)
    return origem.existe and areas.e_principal(origem) and areas.mesma_area(origem.area, alvo.area)


def mapa(comp: ciclo.Componente) -> dict[str, Any]:
    nos: dict[str, dict[str, Any]] = {}
    ligacoes: list[dict[str, Any]] = []
    frases: list[str] = []

    def no(tipo: str, nome: str, estado: str = "") -> str:
        key = f"{tipo}:{nome}"
        nos.setdefault(key, {"id": key, "tipo": tipo, "nome": nome, "estado": estado})
        return key

    def liga(de: str, para: str, rotulo: str, natureza: str) -> None:
        ligacoes.append({"de": de, "para": para, "rotulo": rotulo, "natureza": natureza})

    centro = no(comp.tipo, comp.nome, comp.estado())
    nos[centro]["centro"] = True
    todos = [c for c in ciclo.listar() if c != comp]
    agentes = [c for c in todos if c.tipo == ciclo.AGENTE and c.estado() != ciclo.RETIRADO]

    # --- declaradas ----------------------------------------------------------------
    if comp.tipo == ciclo.AGENTE:
        for s in comp.skills_ligadas():
            sc = ciclo.Componente(ciclo.SKILL, s)
            liga(centro, no(ciclo.SKILL, s, sc.estado() if sc.existe else ""), "uses the skill", "declarada")
            frases.append(f"Uses the skill {s}.")
        ferramentas = _ferramentas_totais(comp)
    else:
        for a in ciclo.agentes_que_usam(comp.nome):
            ac = ciclo.Componente(ciclo.AGENTE, a)
            liga(no(ciclo.AGENTE, a, ac.estado() if ac.existe else ""), centro, "learns this skill", "declarada")
            frases.append(f"It is taught to agent {a}.")
        ferramentas = comp.ferramentas

    for fonte in sorted(catalogo.fontes_usadas(ferramentas)):
        f_id = no("fonte", fonte)
        escreve = _altera(ferramentas, fonte) or (
            fonte in {f.nome for f in catalogo._fontes_gmail()}
            and any(f.get("tipo") in ("email_responder", "email_enviar") for f in ferramentas)
        )
        liga(centro, f_id, "reads and writes" if escreve else "reads", "declarada")
        partilham = []
        for outro in todos:
            try:
                ferr_outro = _ferramentas_totais(outro) if outro.tipo == ciclo.AGENTE else outro.ferramentas
            except Exception:  # noqa: BLE001
                continue
            if fonte in catalogo.fontes_usadas(ferr_outro):
                liga(no(outro.tipo, outro.nome, outro.estado()), f_id, "also uses", "declarada")
                partilham.append(outro.nome)
        frases.append(
            f"{'Reads and writes' if escreve else 'Reads'} the source {fonte}"
            + (f", which is also used by {', '.join(partilham)}." if partilham else ".")
        )

    # --- ligações aprovadas -----------------------------------------------------------
    declaradas: set[tuple[str, str]] = set()
    if comp.tipo == ciclo.AGENTE:
        for de in comp.ligacoes_aprovadas():
            declaradas.add((de, comp.nome))
            liga(no(ciclo.AGENTE, de), centro, "approved link", "declarada")

    # --- a receção da caixa de email passa os pedidos aos principais das áreas ---------
    from . import areas

    e_rececao = comp.tipo == ciclo.AGENTE and areas.e_rececao(comp)
    if e_rececao:
        principais = [a for a in agentes if areas.e_principal(a)]
        for a in principais:
            liga(centro, no(ciclo.AGENTE, a.nome, a.estado()), "passes requests", "declarada")
        frases.append(f"Passes each {'chat message' if areas.e_rececao_do_chat(comp) else 'email'} to the main agent of the area that handles it"
                      + (f": {', '.join(a.nome for a in principais)}." if principais else "."))
    elif comp.tipo == ciclo.AGENTE and areas.e_principal(comp):
        for a in areas.rececoes():
            o_que = "chat messages" if areas.e_rececao_do_chat(a) else "emails"
            liga(no(ciclo.AGENTE, a.nome, a.estado()), centro, f"passes the {o_que}", "declarada")
            frases.append(f"Gets the area's {o_que} from {a.nome}.")

    # --- prováveis (só agentes) -----------------------------------------------------
    if comp.tipo == ciclo.AGENTE and not e_rececao:
        agentes = [a for a in agentes if not areas.e_rececao(a)]  # ninguém lhe pede ajuda
        meu_texto = _texto_para_procurar(comp)
        minhas_caps = _capacidades(comp)
        if _chama_agentes(comp):
            alvos = []
            for a in agentes:
                da_minha_area = areas.e_principal(comp) and areas.mesma_area(comp.area, a.area)
                if not da_minha_area and not _capacidades(a) & meu_texto:
                    continue  # um principal passa pedidos a todos os especialistas da sua área
                d = _destino_visivel(comp, a)  # especialista de outra área -> o principal dela
                if d is not None and d != comp and d not in alvos and d.estado() != ciclo.RETIRADO:
                    alvos.append(d)
            for a in alvos:
                liga(centro, no(ciclo.AGENTE, a.nome, a.estado()), "should ask for help", "provavel")
            if alvos:
                frases.append(f"Should ask for help from: {', '.join(a.nome for a in alvos)}.")
            else:
                frases.append("Can ask other agents for help, but the instructions don't name any in particular.")
        chamadores = [
            a for a in agentes
            if _chama_agentes(a) and len(minhas_caps & _texto_para_procurar(a)) >= 1
            and _destino_visivel(a, comp) == comp
        ]
        for a in chamadores:
            liga(no(ciclo.AGENTE, a.nome, a.estado()), centro, "should ask it for help", "provavel")
        if chamadores:
            frases.append(
                f"Agents that should call it once it is in production: {', '.join(a.nome for a in chamadores)}."
            )
        elif minhas_caps:
            frases.append(
                "No existing agent mentions these capabilities in its instructions; agents that ask "
                "others for help can find it by the keywords: " + ", ".join(sorted(minhas_caps)) + "."
            )

    # --- observadas ------------------------------------------------------------------
    alvo = comp.nome if comp.tipo == ciclo.AGENTE else comp.agente_de_teste
    vistos = set()
    por_aprovar: list[dict[str, str]] = []
    observadas = relacoes.chamadas(alvo) if alvo else []
    if comp.tipo == ciclo.AGENTE:
        # Os caminhos guardados sobrevivem a um reinício e incluem os de produção, que
        # acontecem noutro processo (o executor).
        observadas = observadas + [
            {"de": comp.nome, "para": c["para"], "stage": f} for c in caminhos.para_portal(comp.nome) for f in c["fases"]
        ]
    for ch in observadas:
        key = (ch["de"], ch["para"])
        if key in vistos:
            continue
        vistos.add(key)
        de = no(ciclo.AGENTE, ch["de"]) if ch["de"] != comp.nome else centro
        para = no(ciclo.AGENTE, ch["para"]) if ch["para"] != comp.nome else centro
        liga(de, para, f"called ({'test' if ch['stage'] == 'teste' else 'production'})", "observada")
        alvo_c = ciclo.Componente(ciclo.AGENTE, ch["para"])
        onde = "In tests" if ch["stage"] == "teste" else "In production"
        aprovada = key in declaradas or _ligacao_natural(ch["de"], alvo_c) or (
            alvo_c.existe and ch["de"] in alvo_c.ligacoes_aprovadas()
        )
        if aprovada:
            frases.append(f"{onde}, {ch['de']} called {ch['para']}.")
        else:
            por_aprovar.append({"de": ch["de"], "para": ch["para"], "area": alvo_c.area if alvo_c.existe else ""})
            frases.append(
                f"{onde}, {ch['de']} called {ch['para']}, which it found by searching: "
                f"the approver of {ch['para']} has to approve this link."
            )

    return {"centro": centro, "nos": list(nos.values()), "ligacoes": ligacoes, "resumo": frases,
            "ligacoes_por_aprovar": por_aprovar}


# --- Diagrama de fluxo: por onde entra o pedido e por onde sai a resposta -------------------
LEITURAS = {
    "sheet_ler": "Reads the Sheet {fonte}",
    "kb_procurar": "Looks up the knowledge base {fonte}",
    "email_ler": "Reads emails from the HR inbox",
    "dias_uteis": "Works out working days{com_feriados}",
    "data_hoje": "Checks today's date",
}
ESCRITAS = {
    "sheet_acrescentar": "Adds rows to the Sheet {fonte}",
    "sheet_atualizar": "Changes rows in the Sheet {fonte}",
    "email_responder": "Replies to the sender by email",
    "email_enviar": "Sends new emails", "perguntar_esperar": "Asks somebody and waits for the answer",
}


def _texto_ferramenta(modelo: str, f: dict[str, Any]) -> str:
    fonte = f.get("fonte", "")
    return modelo.format(fonte=fonte, com_feriados=f" (public holidays: {fonte})" if fonte else "")


def _fluxo_agente(comp: ciclo.Componente, destaque_skill: str | None = None) -> dict[str, Any]:
    """Entradas -> agente (com skills) -> consultas (dados e outros agentes) -> saídas."""
    d = comp.definicao()
    m = mapa(comp)
    entradas: list[dict[str, Any]] = [
        {"tipo": "portal", "nome": "Portal", "descricao": "Chat in the portal (and tests)"}
    ]
    if any(g.get("tipo") == "email_novo" for g in d.get("gatilhos") or []):
        entradas.append({"tipo": "email", "nome": "HR inbox", "descricao": "Each new email is handed to the agent"})
    chamadores: dict[str, str] = {}
    for lig in m["ligacoes"]:
        if lig["para"] == m["centro"] and lig["de"].startswith("agente:"):
            nome = lig["de"].split(":", 1)[1]
            if lig["natureza"] == "observada" or nome not in chamadores:
                chamadores[nome] = lig["natureza"]
    for nome, natureza in chamadores.items():
        entradas.append({
            "tipo": "agente", "nome": nome, "natureza": natureza,
            "descricao": "Request over A2A · " + ("seen in tests" if natureza == "observada" else "likely"),
        })

    skills = []
    for s in comp.skills_ligadas():
        sc = ciclo.Componente(ciclo.SKILL, s)
        skills.append({"nome": s, "estado": sc.estado() if sc.existe else "", "destaque": s == destaque_skill})

    consultas: list[dict[str, Any]] = []
    saidas: list[dict[str, Any]] = []
    vistos: set[str] = set()
    origem_por_ferramenta: list[tuple[dict[str, Any], str | None]] = [(f, None) for f in comp.ferramentas]
    for s in skills:
        sc = ciclo.Componente(ciclo.SKILL, s["nome"])
        if sc.existe:
            origem_por_ferramenta += [(f, s["nome"]) for f in sc.ferramentas]
    for f, skill in origem_por_ferramenta:
        tipo = f.get("tipo", "")
        if tipo in LEITURAS:
            texto = _texto_ferramenta(LEITURAS[tipo], f)
            alvo = consultas
            altera = False
        elif tipo in ESCRITAS:
            texto = _texto_ferramenta(ESCRITAS[tipo], f)
            alvo = saidas
            altera = True
        else:
            continue
        if texto in vistos:
            continue
        vistos.add(texto)
        alvo.append({"tipo": "dados", "nome": texto, "via_skill": skill, "simulado_em_teste": altera})

    alvos_agentes: dict[str, str] = {}
    for lig in m["ligacoes"]:
        if lig["de"] == m["centro"] and lig["para"].startswith("agente:"):
            nome = lig["para"].split(":", 1)[1]
            if lig["natureza"] == "observada" or nome not in alvos_agentes:
                alvos_agentes[nome] = lig["natureza"]
    for nome, natureza in alvos_agentes.items():
        consultas.append({
            "tipo": "agente", "nome": f"Asks {nome} for help", "agente": nome, "natureza": natureza,
            "descricao": "seen in tests" if natureza == "observada" else "likely",
        })
    if _chama_agentes(comp) and not alvos_agentes:
        consultas.append({"tipo": "agente", "nome": "Can ask other agents for help", "natureza": "provavel"})

    respostas = ["in the portal"] + [f"to agent {n}" for n in chamadores]
    saidas.insert(0, {"tipo": "resposta", "nome": "Answer to the requester", "descricao": ", ".join(respostas)})
    return {
        "agente": {"nome": comp.nome, "estado": comp.estado()},
        "entradas": entradas,
        "skills": skills,
        "consultas": consultas,
        "saidas": saidas,
    }


def fluxo(comp: ciclo.Componente) -> list[dict[str, Any]]:
    """Diagrama de fluxo de um agente; numa skill, um por cada agente que a aprende (skill em destaque)."""
    if comp.tipo == ciclo.AGENTE:
        return [_fluxo_agente(comp)]
    out = []
    for nome in ciclo.agentes_que_usam(comp.nome):
        agente = ciclo.Componente(ciclo.AGENTE, nome)
        if agente.existe:
            out.append(_fluxo_agente(agente, destaque_skill=comp.nome))
    return out


# --- Workflow (estilo n8n): o fluxo do pedido e o mapa de relações num só diagrama ----------
ICONES = {
    "sheet_ler": "folha", "sheet_acrescentar": "folha", "sheet_atualizar": "folha",
    "kb_procurar": "livro", "email_ler": "email", "email_responder": "email", "email_enviar": "email",
    "dias_uteis": "calendario", "data_hoje": "calendario",
}
_FORCA = {"observada": 3, "declarada": 2, "provavel": 1}


def _juntar(ligs: list[dict[str, Any]]) -> tuple[str, str]:
    """Rótulo e natureza (a mais forte) de várias ligações entre os mesmos dois nós."""
    natureza = max((lig["natureza"] for lig in ligs), key=lambda n: _FORCA.get(n, 0))
    if natureza == "observada":
        return "called in tests", natureza
    return next(lig["rotulo"] for lig in ligs if lig["natureza"] == natureza), natureza


def _tem_email(c: ciclo.Componente) -> bool:
    try:
        return any(g.get("tipo") == "email_novo" for g in c.definicao().get("gatilhos") or [])
    except Exception:  # noqa: BLE001
        return False


def _workflow_agente(comp: ciclo.Componente, destaque_skill: str | None = None) -> dict[str, Any]:
    f = _fluxo_agente(comp, destaque_skill)
    m = mapa(comp)
    centro = m["centro"]
    por_aprovar = {(p["de"], p["para"]) for p in m.get("ligacoes_por_aprovar") or []}

    def ligs(de: str | None = None, para: str | None = None) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        for lig in m["ligacoes"]:
            if de and lig["de"] == de and lig["para"].startswith("agente:"):
                out.setdefault(lig["para"], []).append(lig)
            if para and lig["para"] == para and lig["de"].startswith("agente:"):
                out.setdefault(lig["de"], []).append(lig)
        return out

    def estado(nome: str) -> str:
        c = ciclo.Componente(ciclo.AGENTE, nome)
        return c.estado() if c.existe else ""

    # Quem mais usa cada fonte (para dizer "também usada por" no nó de dados).
    partilha: dict[str, list[str]] = {}
    for lig in m["ligacoes"]:
        if lig["rotulo"] == "also uses" and lig["para"].startswith("fonte:"):
            partilha.setdefault(lig["para"].split(":", 1)[1], []).append(lig["de"].split(":", 1)[1])

    from . import areas

    # Entradas: as portas reais (email) primeiro; o portal é só o chat de testes.
    entradas: list[dict[str, Any]] = []
    for e in f["entradas"]:
        if e["tipo"] == "email":
            entradas.append({"id": "entrada:email", "tipo": "email", "nome": "HR inbox",
                             "sub": "each new email", "rotulo": "new email", "natureza": "declarada",
                             "porta_real": True})
    chamadores = ligs(para=centro)
    principal = areas.principal_da_area(comp.area) if not areas.encaminha(comp) else None
    if principal is not None and principal.nome != comp.nome:
        # O principal da área encaminha os pedidos da área para os especialistas.
        chave = f"agente:{principal.nome}"
        chamadores = {chave: [{"rotulo": "routes the area's requests", "natureza": "declarada"}]
                      + chamadores.get(chave, []), **{k: v for k, v in chamadores.items() if k != chave}}
    for no_id, ls in chamadores.items():
        nome = no_id.split(":", 1)[1]
        rotulo, natureza = _juntar(ls)
        c = ciclo.Componente(ciclo.AGENTE, nome)
        e_principal = c.existe and areas.e_principal(c)
        entradas.append({"id": "entrada:" + no_id, "tipo": "agente", "nome": nome,
                         "sub": "Main agent of the area" if e_principal
                         else "Chat reception" if c.existe and areas.e_rececao_do_chat(c)
                         else "Email reception" if c.existe and areas.e_rececao(c) else "Agent · asks over A2A",
                         "estado": estado(nome), "rotulo": rotulo, "natureza": natureza,
                         "por_aprovar": (nome, comp.nome) in por_aprovar,
                         "via_email": c.existe and _tem_email(c)})
    entradas.append({"id": "entrada:portal", "tipo": "portal", "nome": "Portal",
                     "sub": "test chat only", "rotulo": "test", "natureza": "declarada", "so_teste": True})

    aviso = ""
    if any(e.get("porta_real") or e.get("via_email") for e in entradas):
        pass  # algum email já chega a este agente
    elif principal is not None and any(_tem_email(c) for c in areas.rececoes()):
        pass  # a receção da caixa passa os emails da área ao principal dela
    elif areas.e_principal(comp) and not _tem_email(comp):
        aviso = (f"{comp.nome} is the main agent of the area but has no email trigger yet: "
                 "for now requests only arrive through the portal's test chat.")
    elif principal is not None and not _tem_email(principal) and not _tem_email(comp):
        aviso = (f"The area's main agent, {principal.nome}, has no email trigger yet: for now requests "
                 "only reach this agent through the portal's test chat.")
    elif principal is None and not areas.e_principal(comp) and not _tem_email(comp):
        aviso = "This area has no main agent yet, so no email reaches this agent: only the portal's test chat."

    ferramentas: list[dict[str, Any]] = []
    for s in f["skills"]:
        ferramentas.append({"id": f"skill:{s['nome']}", "tipo": "skill", "icone": "skill", "nome": s["nome"],
                            "sub": "Skill", "estado": s["estado"], "destaque": s["destaque"],
                            "pai": centro, "rotulo": "skill", "natureza": "declarada"})
    saidas: list[dict[str, Any]] = [{
        "id": "saida:resposta", "tipo": "resposta", "icone": "resposta", "nome": "Answer to the requester",
        "sub": f["saidas"][0]["descricao"], "pai": centro, "rotulo": "answers", "natureza": "declarada",
    }]
    vistos: set[str] = set()
    origens = [(x, None) for x in comp.ferramentas]
    for s in f["skills"]:
        sc = ciclo.Componente(ciclo.SKILL, s["nome"])
        if sc.existe:
            origens += [(x, s["nome"]) for x in sc.ferramentas]
    for x, skill in origens:
        tipo = x.get("tipo", "")
        modelo = LEITURAS.get(tipo) or ESCRITAS.get(tipo)
        if not modelo:
            continue
        texto = _texto_ferramenta(modelo, x)
        if texto in vistos:
            continue
        vistos.add(texto)
        fonte = x.get("fonte") or ""
        if not fonte and tipo.startswith("email_"):
            fonte = next(iter(catalogo.fontes_usadas([x])), "")
        proprios = {comp.nome, *(s["nome"] for s in f["skills"])}
        outros = [n for n in partilha.get(fonte, []) if n not in proprios]
        sub = (f"source {fonte}" if fonte else "") + (f" · also used by {', '.join(outros)}" if outros else "")
        item = {"id": f"acao:{len(vistos)}", "tipo": "dados", "icone": ICONES.get(tipo, "dados"), "nome": texto,
                "sub": sub, "pai": f"skill:{skill}" if skill else centro, "via_skill": skill,
                "natureza": "declarada"}
        if tipo in ESCRITAS:
            item.update(rotulo="changes", simulado_em_teste=True)
            saidas.append(item)
        else:
            item.update(rotulo="looks up")
            ferramentas.append(item)
    for no_id, ls in ligs(de=centro).items():
        nome = no_id.split(":", 1)[1]
        rotulo, natureza = _juntar(ls)
        if principal is not None and nome == principal.nome and natureza == "provavel":
            continue  # o principal já aparece como entrada; "provável" aqui só confunde
        ferramentas.append({"id": "consulta:" + no_id, "tipo": "agente", "icone": "agente", "nome": nome,
                            "sub": "Agent · asked for help", "estado": estado(nome), "pai": centro,
                            "rotulo": rotulo, "natureza": natureza,
                            "por_aprovar": (comp.nome, nome) in por_aprovar})
    if _chama_agentes(comp) and not any(x["tipo"] == "agente" for x in ferramentas):
        ferramentas.append({"id": "agente:*", "tipo": "agente", "icone": "pesquisa", "nome": "Other agents",
                            "sub": "finds them by searching", "pai": centro, "rotulo": "can ask for help",
                            "natureza": "provavel"})
    return {"agente": {"id": centro, "nome": comp.nome, "estado": comp.estado()},
            "entradas": entradas, "ferramentas": ferramentas, "saidas": saidas, "aviso": aviso}


def workflow(comp: ciclo.Componente) -> list[dict[str, Any]]:
    """Um workflow por agente (numa skill, um por cada agente que a aprende, com a skill em destaque):
    entradas -> agente -> saídas, com skills, dados e agentes consultados por baixo do agente."""
    if comp.tipo == ciclo.AGENTE:
        return [_workflow_agente(comp)]
    out = []
    for nome in ciclo.agentes_que_usam(comp.nome):
        agente = ciclo.Componente(ciclo.AGENTE, nome)
        if agente.existe:
            out.append(_workflow_agente(agente, destaque_skill=comp.nome))
    return out
