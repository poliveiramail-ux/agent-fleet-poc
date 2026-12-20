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

import logging
import re
from typing import Any

import yaml

from . import ciclo
from .texto import normalize

logger = logging.getLogger(__name__)

PRINCIPAL, ESPECIALISTA = "principal", "especialista"
PREFIXO = "principal_"
PENDENCIA_AREA = "area_em_falta"

INSTRUCAO_PRINCIPAL = """
És o agente principal da área "{area}". És o ponto de entrada da área: os colaboradores
e os agentes de outras áreas falam contigo, e tu encaminhas. NÃO resolves casos
sozinho, nem com o que sabes de cor: quem resolve são os especialistas da área.

Como trabalhas:
1. Usa especialistas_da_area para veres quem trata de quê nesta área.
2. Se o pedido é desta área, passa-o com call_agent ao especialista certo, com todo o
   contexto, e devolve a resposta dele. Se forem precisos vários especialistas,
   chama-os um a um e junta as respostas.
3. Se o pedido (ou parte dele) pertence a OUTRA área, procura o agente principal dessa
   área com find_agents e passa-lhe essa parte com call_agent. Cada parte é tratada pela
   área que é dona da ação ou dos dados, não pela área de quem pede.
4. Junta tudo numa só resposta e diz que área deu cada parte, por exemplo
   "(Jurídico laboral)".
5. Se não há especialista nem área que trate do pedido, ou se não tens a certeza de
   quem é, diz isso claramente e pergunta a quem pediu. Nunca inventes uma resposta.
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


def resumo_especialista(c: ciclo.Componente, publicado: bool) -> dict[str, Any]:
    """Nome, descrição e capacidades (da versão publicada, em produção)."""
    from .config import load_config

    try:
        path = (c.dir_publicado if publicado and c.dir_publicado.is_dir() else c.dir) / "agent.yaml"
        cfg = load_config(path)
        return {"nome": c.nome, "descricao": cfg.description, "capacidades": list(cfg.capabilities)}
    except Exception:  # noqa: BLE001
        return {"nome": c.nome, "descricao": c.descricao, "capacidades": []}


def definicao_principal(area: str, aprovador: str = "", testes: list[dict[str, str]] | None = None) -> dict[str, Any]:
    from .criador import DEFAULT_MODEL
    import os

    return {
        "name": nome_principal(area),
        "description": (
            f"Agente principal da área {area}: recebe os pedidos da área e passa-os ao "
            "especialista certo ou ao agente principal de outra área."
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
    return [
        {"pergunta": t["pergunta"],
         "esperado": f"Passa o pedido a {especialista.nome} e devolve a resposta dele ({t['esperado']})".strip()}
        for t in especialista.testes
    ]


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
        "# Agente principal da área, criado pela plataforma a partir do modelo (fleet/areas.py).\n"
        "# Encaminha pedidos; vai para produção junto com o primeiro especialista da área.\n"
        + yaml.safe_dump(d, allow_unicode=True, sort_keys=False, width=100),
        encoding="utf-8",
    )
    comp.registar("guardado", por="plataforma",
                  detalhe=f"principal da área criado com {especialista.nome}" if especialista else "principal da área criado")
    for p in pendencias or []:
        comp.acrescentar_pendencia(p)
    return comp


def manter() -> list[str]:
    """Chamado na sincronização do portal. Devolve o que mudou.

    - Rascunhos cuja área já existe na Sheet, com aprovador, voltam a teste.
    - Áreas com especialistas e sem principal (ex.: agentes de antes desta regra)
      ganham o principal, em teste.
    """
    from . import aprovadores

    mudancas: list[str] = []
    try:
        lista = aprovadores.areas()
    except Exception as e:  # noqa: BLE001
        logger.info("Áreas não verificadas (lista de aprovadores indisponível): %s", e)
        return mudancas
    validas = {normalize(a["area"]).strip(): a for a in lista if a.get("aprovador")}
    agentes = ciclo.listar(ciclo.AGENTE)
    for c in agentes:
        pend = [p for p in c.pendencias() if p.get("tipo") == PENDENCIA_AREA]
        if pend and normalize(c.area).strip() in validas:
            c.resolver_pendencia(PENDENCIA_AREA, por="plataforma")
            mudancas.append(f"{c.nome}: a área {c.area} já existe; voltou a teste")
    for c in agentes:
        if e_principal(c) or not c.area or c.estado() in (ciclo.RETIRADO, ciclo.RASCUNHO):
            continue
        linha = validas.get(normalize(c.area).strip())
        if linha and principal_da_area(c.area) is None:
            p = criar_principal(linha["area"], linha.get("aprovador", ""), c)
            mudancas.append(f"{p.nome}: criado para a área {linha['area']}")
    return mudancas
