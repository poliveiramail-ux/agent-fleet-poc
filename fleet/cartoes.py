"""O cartão A2A de cada agente, para decidir em tempo de desenho quem já faz o quê.

É a mesma fonte que a descoberta entre agentes usa quando chega um pedido
(find_agents -> registo -> cartão). O que um agente sabe fazer é o que o cartão
apresenta: a descrição, as capacidades (etiquetas) e as skills. O nome não conta.

Um agente que não está no registo (rascunho, ou registo sem ligação) é visto pelo
cartão que publicaria: é gerado aqui pela mesma função que o publica.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from google.adk.skills import load_skill_from_dir

from . import areas, ciclo, registry_client
from .agent_card import TAG_INTERNO, TAG_PRINCIPAL, TAG_PROCESSO, area_do_cartao, build_card_dict, e_principal, e_rececao
from .config import AgentConfig, load_config
from .skills import LoadedSkill, find_skill_dir
from .texto import normalize, tokens

logger = logging.getLogger(__name__)

PALAVRAS_EM_COMUM = 3  # a partir daqui, dois cartões podem descrever o mesmo trabalho
PEDIDOS_EM_PARALELO = 10
SEGUNDOS_DO_REGISTO = 15


def ler_copia(copia: dict[str, Any]) -> tuple[AgentConfig, list[LoadedSkill]]:
    """A configuração e as skills de uma cópia (plataforma.copias_desejadas): o que faz o cartão dela."""
    skills = []
    cfg = load_config(copia["dir"] / "agent.yaml")
    for s in dict.fromkeys([*cfg.skills, *copia["extra"]]):
        pasta = find_skill_dir(s, copia["dir"], copia["skills_path"])
        skills.append(LoadedSkill(skill=load_skill_from_dir(pasta), path=pasta))  # sem carregar as ferramentas
    return cfg, skills


def _resumo(card: dict[str, Any], stage: str, origem: str) -> dict[str, Any]:
    """Só o que apresenta o agente. A primeira skill do cartão é o próprio agente."""
    propria, *outras = card.get("skills") or [{}]
    return {
        "nome": card["name"],
        "descricao": card.get("description", ""),
        "capacidades": [t for t in propria.get("tags") or [] if t not in (TAG_INTERNO, TAG_PRINCIPAL)],
        "exemplos": list(propria.get("examples") or []),
        "skills": [{"nome": s.get("name", ""), "descricao": s.get("description", ""),
                    "capacidades": list(s.get("tags") or []), "exemplos": list(s.get("examples") or [])} for s in outras],
        "area": area_do_cartao(card),
        "fase": stage,
        "origem": origem,
    }


def gerados() -> list[dict[str, Any]]:
    """O cartão que cada especialista publica (o de produção, se o tiver), sem ir ao registo.

    Os agentes principais e as receções ficam de fora: só encaminham, não fazem passos.
    """
    from .plataforma import copia_atual, copias_desejadas  # as cópias que correm e se registam

    copias = copias_desejadas({})
    out = []
    for c in ciclo.listar(ciclo.AGENTE):
        stage = next((s for s in (ciclo.PRODUCAO, ciclo.TESTE) if (c.nome, s) in copias), None)
        rascunho = stage is None and c.estado() == ciclo.RASCUNHO  # não corre, mas já se sabe o que vai fazer
        if (stage is None and not rascunho) or areas.encaminha(c):
            continue
        try:
            copia = copia_atual(c) if rascunho else copias[(c.nome, stage)]
            out.append(_resumo(build_card_dict(*ler_copia(copia)), stage or ciclo.RASCUNHO, "definition"))
        except Exception as e:  # noqa: BLE001
            logger.warning("Could not build the card of '%s': %s", c.nome, e)
    return out


async def do_registo() -> list[dict[str, Any]]:
    """Os mesmos agentes, com o cartão que está no registo; o gerado só quando lá não está."""
    vagas = asyncio.Semaphore(PEDIDOS_EM_PARALELO)

    async def ler(gerado: dict[str, Any]) -> dict[str, Any]:
        if gerado["fase"] == ciclo.RASCUNHO:
            return gerado
        try:
            async with vagas:
                card = await asyncio.wait_for(
                    registry_client.get_card(gerado["nome"], gerado["fase"]), SEGUNDOS_DO_REGISTO)
        except Exception as e:  # noqa: BLE001
            logger.warning("Could not read the card of '%s' in the registry: %s", gerado["nome"], e)
            card = None
        return _resumo(card, gerado["fase"], "registry") if card else gerado

    return list(await asyncio.gather(*(ler(g) for g in gerados())))


async def especialistas_da_area(area: str, stages: str) -> list[dict[str, Any]]:
    """Os especialistas de uma área que estão no registo, pelo cartão. É como o principal os encontra."""
    return [
        _resumo(e["card"], e["stage"], "registry") for e in await registry_client.listar(stages)
        if not e_principal(e["card"]) and not e_rececao(e["card"]) and areas.mesma_area(area_do_cartao(e["card"]), area)
    ]


async def areas_com_principal(stages: str) -> list[dict[str, Any]]:
    """As áreas com agente principal no registo, e o que dizem tratar os cartões dos especialistas delas.
    Os processos em produção de uma área vêm no cartão do principal, que é quem os começa.
    É como as receções (chat e email) e os principais encontram as áreas."""
    registados = [e["card"] for e in await registry_client.listar(stages)]
    out = []
    for card in filter(e_principal, registados):
        area = area_do_cartao(card)
        dela = [_resumo(c, "", "registry") for c in registados
                if not e_principal(c) and not e_rececao(c) and areas.mesma_area(area_do_cartao(c), area)]
        processos = [s for s in card.get("skills") or [] if TAG_PROCESSO in (s.get("tags") or [])]
        chaves = {k for e in dela for k in e["capacidades"]} | {s["name"] for s in processos}
        chaves |= {k for e in dela for s in e["skills"] for k in (s["nome"], *s["capacidades"])}
        out.append({
            "area": area,
            "principal": card["name"],
            "trata": [t for e in dela for t in (e["descricao"], *(s["descricao"] for s in e["skills"])) if t]
            + [f"{s['name']}. {s.get('description', '')}" for s in processos],
            "exemplos": [x for e in dela for x in e["exemplos"]],
            "palavras_chave": sorted(chaves),
        })
    return sorted(out, key=lambda a: normalize(a["area"]))


def palavras(cartao: dict[str, Any]) -> set[str]:
    """O que o cartão diz que o agente faz: sem o nome."""
    partes = [cartao["descricao"], *cartao["capacidades"]]
    for s in cartao["skills"]:
        partes += [s["descricao"], *s["capacidades"]]
    return tokens(" ".join(partes))


def parecidos(cartao: dict[str, Any], existentes: list[dict[str, Any]]) -> list[str]:
    """Agentes cujo cartão tem palavras em comum com este, sem contar os nomes. É só um aviso:
    comparar o significado é trabalho do assistente."""
    q = palavras(cartao)
    comuns = {e["nome"]: len(q & palavras(e)) for e in existentes}
    return sorted((n for n, k in comuns.items() if k >= PALAVRAS_EM_COMUM), key=lambda n: -comuns[n])
