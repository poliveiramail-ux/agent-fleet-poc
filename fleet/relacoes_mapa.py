"""Mapa de relações de um agente ou skill, mostrado na fase de teste.

Junta três tipos de ligação:
  - declaradas: skills que o agente usa, agentes que aprendem a skill, fontes de dados;
  - prováveis: agentes que ele deve chamar (capacidades deles que aparecem nas suas
    instruções) e agentes que o devem chamar (as capacidades dele aparecem nas
    instruções de agentes que pedem ajuda a outros);
  - observadas: chamadas reais entre agentes feitas durante os testes.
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
    for ch in relacoes.chamadas(alvo) if alvo else []:
        key = (ch["de"], ch["para"])
        if key in vistos:
            continue
        vistos.add(key)
        de = no(ciclo.AGENTE, ch["de"]) if ch["de"] != comp.nome else centro
        para = no(ciclo.AGENTE, ch["para"]) if ch["para"] != comp.nome else centro
        liga(de, para, f"chamou ({ch['stage']})", "observada")
        frases.append(f"Nos testes, {ch['de']} chamou {ch['para']}.")

    return {"centro": centro, "nos": list(nos.values()), "ligacoes": ligacoes, "resumo": frases}
