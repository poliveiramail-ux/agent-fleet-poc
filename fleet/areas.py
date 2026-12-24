"""Áreas e agente principal de cada área.

Cada área da organização (as áreas da Sheet de aprovadores) tem UM agente
principal: o ponto de entrada da área e o único agente dela que se vê de fora.
O principal encaminha e orquestra, não resolve casos: passa cada pedido ao
especialista certo da área ou ao principal de outra área.

  - O principal é criado sozinho, a partir do modelo deste módulo, quando se cria o
    primeiro especialista da área. Os dois vão juntos para teste e são aprovados
    juntos: o principal nunca vai sozinho para produção (ver fleet/ciclo.py).
  - Fora da área só se encontram principais (fleet/a2a_tools.py filtra a pesquisa).
  - Uma área que não está na Sheet de aprovadores, ou não tem aprovador, deixa o
    agente em RASCUNHO e avisa os administradores da plataforma (fleet/pendentes.py).
    Não há aprovador por omissão. Quando a área aparece na Sheet, o rascunho volta a
    teste na sincronização seguinte (manter()).
"""

from __future__ import annotations

import copy
import logging
import re
from typing import Any

import yaml

from . import cache_ficheiros, ciclo
from .texto import normalize

logger = logging.getLogger(__name__)

PRINCIPAL, ESPECIALISTA = "principal", "especialista"
PREFIXO = "principal_"
PENDENCIA_AREA = "area_em_falta"

INSTRUCAO_PRINCIPAL = """
You are the main agent of the "{area}" area. You are the area's entry point: employees
and agents from other areas talk to you, and you route. You do NOT solve cases
on your own, nor from what you know by heart: the area's specialists solve them.

How you work:
1. Use especialistas_da_area to see who handles what in this area.
2. If the request belongs to this area, pass it with call_agent to the right specialist, with all
   the context, and return its answer. If several specialists are needed,
   call them one by one and combine the answers.
3. If the request mixes subjects from several areas, split it into parts. Each part is handled
   by the area that OWNS the action or the data, not by the requester's area. For each part
   from ANOTHER area, see the areas and their main agents with areas_da_organizacao and pass
   that main agent only that part with call_agent (the process number follows on its own).
   An area that is not in that list does not exist yet. You orchestrate:
   wait for the answers and combine them.
4. Put everything into a single answer and say which area gave each part, for example
   "(Labour law)". If a part failed, say which one and why.
5. If you are not sure which area owns a part, ask the requester; if you can't
   ask (e.g. it came by email), use enviar_para_triagem and say that a
   person will route it.
6. If no area handles the request, use registar_sem_dono (the area approver is
   notified) and say so clearly. Never make up an answer.
Reply in the language the request was written in.
""".strip()


def slug(area: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", normalize(area)).strip("_")


def nome_principal(area: str) -> str:
    return (PREFIXO + slug(area))[:62].rstrip("_")


def mesma_area(a: str, b: str) -> bool:
    return bool(a.strip()) and normalize(a).strip() == normalize(b).strip()


def papel(comp: ciclo.Componente) -> str:
    if comp.tipo != ciclo.AGENTE:
        return ""
    try:
        return str(comp.definicao().get("papel") or ESPECIALISTA)
    except Exception:  # noqa: BLE001
        return ESPECIALISTA


def e_principal(comp: ciclo.Componente) -> bool:
    return papel(comp) == PRINCIPAL


def principal_da_area(area: str) -> ciclo.Componente | None:
    if not area.strip():
        return None
    for c in ciclo.listar(ciclo.AGENTE):
        if e_principal(c) and mesma_area(c.area, area):
            return c
    return None


def especialistas(area: str, incluir_teste: bool = False) -> list[ciclo.Componente]:
    """Especialistas da área em produção (e em teste, se incluir_teste)."""
    out = []
    for c in ciclo.listar(ciclo.AGENTE):
        if e_principal(c) or not mesma_area(c.area, area):
            continue
        estado = c.estado()
        if estado == ciclo.RETIRADO:
            continue
        if c.em_producao or (incluir_teste and c.em_teste):
            out.append(c)
    return out


def definicao_principal(area: str, aprovador: str = "", testes: list[dict[str, str]] | None = None) -> dict[str, Any]:
    from .criador import DEFAULT_MODEL
    import os

    return {
        "name": nome_principal(area),
        "description": (
            f"Main agent of the {area} area: receives the area's requests and passes them to the "
            "right specialist or to another area's main agent."
        ),
        "version": "0.1.0",
        "owner": area,
        "area": area,
        "aprovador": aprovador,
        "papel": PRINCIPAL,
        "model": os.environ.get("FLEET_DEFAULT_MODEL", DEFAULT_MODEL),
        "instruction": INSTRUCAO_PRINCIPAL.format(area=area) + "\n",
        "capabilities": [area],
        "ferramentas": [],
        "can_call_agents": True,
        "testes": testes or [],
    }


def testes_do_principal(especialista: ciclo.Componente) -> list[dict[str, str]]:
    """As perguntas de teste do especialista, agora feitas ao principal (tem de encaminhar)."""
    out = []
    for t in especialista.testes:
        if t.get("entre_areas"):
            esperado = f"Splits the request, passes this area's part to {especialista.nome} and the other part to the other area's main agent; combines the answers with each one's area ({t['esperado']})"
        else:
            esperado = f"Passes the request to {especialista.nome} and returns its answer ({t['esperado']})"
        out.append({"pergunta": t["pergunta"], "esperado": esperado, **({"entre_areas": True} if t.get("entre_areas") else {})})
    return out


def outras_areas_com_principal(area: str) -> list[str]:
    """Áreas (além desta) que já têm agente principal em produção."""
    return sorted({
        c.area for c in ciclo.listar(ciclo.AGENTE)
        if e_principal(c) and c.em_producao and not mesma_area(c.area, area)
    })


def criar_principal(area: str, aprovador: str = "", especialista: ciclo.Componente | None = None,
                    pendencias: list[dict[str, str]] | None = None) -> ciclo.Componente:
    """Cria o agente principal da área a partir do modelo (se ainda não existir)."""
    existente = principal_da_area(area)
    if existente:
        return existente
    d = definicao_principal(area, aprovador, testes_do_principal(especialista) if especialista else [])
    comp = ciclo.Componente(ciclo.AGENTE, d["name"])
    comp.dir.mkdir(parents=True, exist_ok=True)
    comp.ficheiro.write_text(
        "# Area main agent, created by the platform from the template (fleet/areas.py).\n"
        "# Routes requests; goes to production together with the area's first specialist.\n"
        + yaml.safe_dump(d, allow_unicode=True, sort_keys=False, width=100),
        encoding="utf-8",
    )
    cache_ficheiros.limpar()
    comp.registar("guardado", por="plataforma",
                  detalhe=f"area main agent created with {especialista.nome}" if especialista else "area main agent created")
    for p in pendencias or []:
        comp.acrescentar_pendencia(p)
    return comp


def atualizar_testes_principais() -> list[str]:
    """Mantém as perguntas de teste de cada principal que ainda não está em produção iguais
    às dos especialistas da área (as de agora, não as do dia em que foi criado).

    Um principal já em produção não é mexido: mudar-lhe as perguntas mudava a versão e
    obrigava a aprová-lo outra vez. Devolve o que mudou.
    """
    mudancas = []
    for p in ciclo.listar(ciclo.AGENTE):
        if not e_principal(p) or p.em_producao or p.estado() == ciclo.RETIRADO:
            continue
        novos: list[dict[str, Any]] = []
        for e in especialistas(p.area, incluir_teste=True):
            novos += testes_do_principal(e)
        if not novos or novos == p.testes:
            continue
        texto = p.ficheiro.read_text(encoding="utf-8")
        cabecalho = "".join(l + "\n" for l in texto.splitlines() if l.startswith("#"))
        d = yaml.safe_load(texto) or {}
        d["testes"] = novos
        p.ficheiro.write_text(cabecalho + yaml.safe_dump(d, allow_unicode=True, sort_keys=False, width=100),
                              encoding="utf-8")
        cache_ficheiros.limpar()
        p.registar("guardado", por="plataforma", detalhe="test questions updated from the area's specialists")
        mudancas.append(f"{p.nome}: test questions updated from the area's specialists")
    return mudancas


def usar_ferramentas(c: ciclo.Componente, novas: list[dict[str, str]]) -> None:
    """Junta ferramentas do catálogo a um agente ou skill, e tira-as das que ele estava à espera."""
    skill = c.tipo == ciclo.SKILL
    d, corpo = ciclo.ler_skill_md(c.ficheiro) if skill else (c.definicao(), "")
    d = copy.deepcopy(d)
    onde, tem, pede = (d["metadata"], "fleet_ferramentas", "fleet_ferramentas_pedidas") if skill else (
        d, "ferramentas", "ferramentas_pedidas")
    atuais, tipos = list(onde.get(tem) or []), {f["tipo"] for f in novas}
    depois = [*atuais, *(f for f in novas if f not in atuais)]
    pedidas = [f for f in onde.get(pede) or [] if f["tipo"] not in tipos]
    if depois == atuais and pedidas == (onde.get(pede) or []):
        return
    onde[tem] = depois
    onde.pop(pede, None)
    if pedidas:
        onde[pede] = pedidas
    gravar_definicao(c, d, corpo)


def gravar_definicao(c: ciclo.Componente, d: dict[str, Any], corpo: str = "") -> None:
    """Escreve o agent.yaml (com os comentários que tinha) ou o SKILL.md (d é o cabeçalho e corpo as instruções)."""
    texto = yaml.safe_dump(d, allow_unicode=True, sort_keys=False, width=100)
    if c.tipo == ciclo.SKILL:
        texto = f"---\n{texto}---\n\n{corpo}\n"
    else:
        texto = "".join(l + "\n" for l in c.ficheiro.read_text(encoding="utf-8").splitlines() if l.startswith("#")) + texto
    c.ficheiro.write_text(texto, encoding="utf-8")
    cache_ficheiros.limpar()


def _usar_ferramentas_pedidas(c: ciclo.Componente) -> bool:
    """Se a equipa técnica já pôs no catálogo todas as ferramentas que o agente ou skill pediu, passa a usá-las."""
    from . import catalogo, permissoes

    pedidas = [{k: v for k, v in f.items() if k != "descricao"} for f in c.ferramentas_pedidas]
    if not pedidas or any(catalogo.validar(f) for f in pedidas):
        return False
    usar_ferramentas(c, pedidas)
    if falta := permissoes.em_falta(c.area, pedidas):
        c.acrescentar_pendencia({"tipo": "permissao_em_falta", "area": c.area, "detalhe": permissoes.explicar(c.area, falta)})
    c.resolver_pendencia("ferramenta_em_falta", por="plataforma")
    return True


def manter() -> list[str]:
    """Chamado na sincronização do portal. Devolve o que mudou.

    - Requisitos em falta que já estão resolvidos (área na Sheet, ferramenta no catálogo,
      permissão da área) fecham-se sozinhos; sem nenhum em falta, o agente ou skill entra em teste.
    - Áreas com especialistas e sem principal (ex.: agentes de antes desta regra)
      ganham o principal, em teste.
    - As perguntas de teste de um principal ainda em teste acompanham as dos especialistas.
    """
    from . import aprovadores

    mudancas: list[str] = atualizar_testes_principais()
    try:
        lista = aprovadores.areas()
    except Exception as e:  # noqa: BLE001
        logger.info("Areas not checked (approvers list unavailable): %s", e)
        return mudancas
    validas = {normalize(a["area"]).strip(): a for a in lista if a.get("aprovador")}
    agentes = ciclo.listar(ciclo.AGENTE)
    for c in agentes:
        pend = [p for p in c.pendencias() if p.get("tipo") == PENDENCIA_AREA]
        if pend and normalize(c.area).strip() in validas:
            c.resolver_pendencia(PENDENCIA_AREA, por="plataforma")
            mudancas.append(f"{c.nome}: the area {c.area} now exists")
    from . import permissoes

    com_ferramentas = [*agentes, *ciclo.listar(ciclo.SKILL)]
    for c in com_ferramentas:
        if any(p.get("tipo") == "ferramenta_em_falta" for p in c.pendencias()) and _usar_ferramentas_pedidas(c):
            mudancas.append(f"{c.nome}: the tools it was waiting for are in the catalogue")
    for c in com_ferramentas:
        if any(p.get("tipo") == "permissao_em_falta" for p in c.pendencias()):
            if not permissoes.em_falta(c.area, c.ferramentas):
                c.resolver_pendencia("permissao_em_falta", por="plataforma")
                mudancas.append(f"{c.nome}: tools authorised by the area")
    for c in agentes:
        if e_principal(c) or not c.area or c.pendencias() or c.estado() == ciclo.RETIRADO:
            continue
        linha = validas.get(normalize(c.area).strip())
        if linha and principal_da_area(c.area) is None:
            p = criar_principal(linha["area"], linha.get("aprovador", ""), c)
            mudancas.append(f"{p.nome}: created for the {linha['area']} area")
    return mudancas
