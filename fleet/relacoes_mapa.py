"""Mapa de relações de um agente ou skill, mostrado na fase de teste.

Junta três tipos de ligação:
  - declaradas: skills que o agente usa, agentes que aprendem a skill, fontes de dados;
  - prováveis: agentes que ele deve chamar (capacidades deles que aparecem nas suas
    instruções) e agentes que o devem chamar (as capacidades dele aparecem nas
    instruções de agentes que pedem ajuda a outros);
  - observadas: chamadas reais entre agentes feitas durante os testes. As que não estão
    declaradas (depende_de) foram descobertas por pesquisa: ficam "por aprovar" até o
    aprovador da área do agente chamado (o dono) as aceitar.
"""

from __future__ import annotations

from typing import Any

from . import catalogo, ciclo, relacoes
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
            liga(centro, no(ciclo.SKILL, s, sc.estado() if sc.existe else ""), "usa a skill", "declarada")
            frases.append(f"Usa a skill {s}.")
        ferramentas = _ferramentas_totais(comp)
    else:
        for a in ciclo.agentes_que_usam(comp.nome):
            ac = ciclo.Componente(ciclo.AGENTE, a)
            liga(no(ciclo.AGENTE, a, ac.estado() if ac.existe else ""), centro, "aprende esta skill", "declarada")
            frases.append(f"É ensinada ao agente {a}.")
        ferramentas = comp.ferramentas

    for fonte in sorted(catalogo.fontes_usadas(ferramentas)):
        f_id = no("fonte", fonte)
        escreve = _altera(ferramentas, fonte) or (
            fonte in {f.nome for f in catalogo._fontes_gmail()}
            and any(f.get("tipo") in ("email_responder", "email_enviar") for f in ferramentas)
        )
        liga(centro, f_id, "lê e escreve" if escreve else "lê", "declarada")
        partilham = []
        for outro in todos:
            try:
                ferr_outro = _ferramentas_totais(outro) if outro.tipo == ciclo.AGENTE else outro.ferramentas
            except Exception:  # noqa: BLE001
                continue
            if fonte in catalogo.fontes_usadas(ferr_outro):
                liga(no(outro.tipo, outro.nome, outro.estado()), f_id, "também usa", "declarada")
                partilham.append(outro.nome)
        frases.append(
            f"{'Lê e escreve' if escreve else 'Lê'} a fonte {fonte}"
            + (f", que também é usada por {', '.join(partilham)}." if partilham else ".")
        )

    # --- dependências declaradas e ligações aprovadas -------------------------------
    declaradas: set[tuple[str, str]] = set()
    for a in [*([comp] if comp.tipo == ciclo.AGENTE else []), *agentes]:
        try:
            deps = list(a.definicao().get("depende_de") or [])
        except Exception:  # noqa: BLE001
            continue
        for d in deps:
            declaradas.add((a.nome, d))
        if a == comp:
            for d in deps:
                dc = ciclo.Componente(ciclo.AGENTE, d)
                liga(centro, no(ciclo.AGENTE, d, dc.estado() if dc.existe else ""), "depende de", "declarada")
            if deps:
                frases.append(f"Depende de: {', '.join(deps)}.")
        elif comp.nome in deps:
            liga(no(ciclo.AGENTE, a.nome, a.estado()), centro, "depende dele", "declarada")
            frases.append(f"O agente {a.nome} depende dele.")
    if comp.tipo == ciclo.AGENTE:
        for de in comp.ligacoes_aprovadas():
            declaradas.add((de, comp.nome))
            liga(no(ciclo.AGENTE, de), centro, "ligação aprovada", "declarada")

    # --- prováveis (só agentes) -----------------------------------------------------
    if comp.tipo == ciclo.AGENTE:
        meu_texto = tokens(_instrucoes(comp))
        minhas_caps = _capacidades(comp)
        if _chama_agentes(comp):
            alvos = [a for a in agentes if _capacidades(a) & meu_texto]
            for a in alvos:
                liga(centro, no(ciclo.AGENTE, a.nome, a.estado()), "deve pedir ajuda a", "provavel")
            if alvos:
                frases.append(f"Deve pedir ajuda a: {', '.join(a.nome for a in alvos)}.")
            else:
                frases.append("Pode pedir ajuda a outros agentes, mas as instruções não referem nenhum em concreto.")
        chamadores = [
            a for a in agentes
            if _chama_agentes(a) and len(minhas_caps & tokens(_instrucoes(a))) >= 1
        ]
        for a in chamadores:
            liga(no(ciclo.AGENTE, a.nome, a.estado()), centro, "deve pedir-lhe ajuda", "provavel")
        if chamadores:
            frases.append(
                f"Agentes que o devem chamar quando estiver em produção: {', '.join(a.nome for a in chamadores)}."
            )
        elif minhas_caps:
            frases.append(
                "Nenhum agente existente refere estas capacidades nas instruções; quem pede ajuda "
                "a outros pode encontrá-lo pelas palavras-chave: " + ", ".join(sorted(minhas_caps)) + "."
            )

    # --- observadas ------------------------------------------------------------------
    alvo = comp.nome if comp.tipo == ciclo.AGENTE else comp.agente_de_teste
    vistos = set()
    por_aprovar: list[dict[str, str]] = []
    for ch in relacoes.chamadas(alvo) if alvo else []:
        key = (ch["de"], ch["para"])
        if key in vistos:
            continue
        vistos.add(key)
        de = no(ciclo.AGENTE, ch["de"]) if ch["de"] != comp.nome else centro
        para = no(ciclo.AGENTE, ch["para"]) if ch["para"] != comp.nome else centro
        liga(de, para, f"chamou ({ch['stage']})", "observada")
        alvo_c = ciclo.Componente(ciclo.AGENTE, ch["para"])
        aprovada = key in declaradas or _ligacao_natural(ch["de"], alvo_c) or (
            alvo_c.existe and ch["de"] in alvo_c.ligacoes_aprovadas()
        )
        if aprovada:
            frases.append(f"Nos testes, {ch['de']} chamou {ch['para']}.")
        else:
            por_aprovar.append({"de": ch["de"], "para": ch["para"], "area": alvo_c.area if alvo_c.existe else ""})
            frases.append(
                f"Nos testes, {ch['de']} chamou {ch['para']} sem o ter declarado (encontrou-o por pesquisa): "
                f"o aprovador de {ch['para']} tem de aprovar esta ligação."
            )

    return {"centro": centro, "nos": list(nos.values()), "ligacoes": ligacoes, "resumo": frases,
            "ligacoes_por_aprovar": por_aprovar}


# --- Diagrama de fluxo: por onde entra o pedido e por onde sai a resposta -------------------
LEITURAS = {
    "sheet_ler": "Lê a Sheet {fonte}",
    "kb_procurar": "Consulta a base de conhecimento {fonte}",
    "email_ler": "Lê emails da caixa do RH",
    "dias_uteis": "Calcula dias úteis{com_feriados}",
    "data_hoje": "Vê a data de hoje",
}
ESCRITAS = {
    "sheet_acrescentar": "Acrescenta linhas na Sheet {fonte}",
    "sheet_atualizar": "Altera linhas na Sheet {fonte}",
    "email_responder": "Responde por email ao remetente",
    "email_enviar": "Envia emails novos",
}


def _texto_ferramenta(modelo: str, f: dict[str, Any]) -> str:
    fonte = f.get("fonte", "")
    return modelo.format(fonte=fonte, com_feriados=f" (feriados: {fonte})" if fonte else "")


def _fluxo_agente(comp: ciclo.Componente, destaque_skill: str | None = None) -> dict[str, Any]:
    """Entradas -> agente (com skills) -> consultas (dados e outros agentes) -> saídas."""
    d = comp.definicao()
    m = mapa(comp)
    entradas: list[dict[str, Any]] = [
        {"tipo": "portal", "nome": "Portal", "descricao": "Conversa no portal (e testes)"}
    ]
    if any(g.get("tipo") == "email_novo" for g in d.get("gatilhos") or []):
        entradas.append({"tipo": "email", "nome": "Caixa do RH", "descricao": "Cada email novo é entregue ao agente"})
    chamadores: dict[str, str] = {}
    for lig in m["ligacoes"]:
        if lig["para"] == m["centro"] and lig["de"].startswith("agente:"):
            nome = lig["de"].split(":", 1)[1]
            if lig["natureza"] == "observada" or nome not in chamadores:
                chamadores[nome] = lig["natureza"]
    for nome, natureza in chamadores.items():
        entradas.append({
            "tipo": "agente", "nome": nome, "natureza": natureza,
            "descricao": "Pedido por A2A · " + ("visto nos testes" if natureza == "observada" else "provável"),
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
            "tipo": "agente", "nome": f"Pede ajuda a {nome}", "agente": nome, "natureza": natureza,
            "descricao": "visto nos testes" if natureza == "observada" else "provável",
        })
    if _chama_agentes(comp) and not alvos_agentes:
        consultas.append({"tipo": "agente", "nome": "Pode pedir ajuda a outros agentes", "natureza": "provavel"})

    respostas = ["no portal"] + [f"ao agente {n}" for n in chamadores]
    saidas.insert(0, {"tipo": "resposta", "nome": "Resposta a quem pediu", "descricao": ", ".join(respostas)})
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
