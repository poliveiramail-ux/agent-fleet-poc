"""Regra fixa da plataforma: um agente encontra outro pelo cartão A2A que está no registo,
nunca pelo nome nem pelas definições internas (ver CLAUDE.md).

Aqui o registo e os ficheiros dizem coisas diferentes de propósito: quem ler os ficheiros
ou se guiar pelo nome é apanhado.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import fleet
from fleet import areas, arquiteto, cache_ficheiros, chat, gatilhos, registry_client
from fleet.agent_card import TAG_INTERNO, TAG_PRINCIPAL
from fleet.builder import FleetAgent
from fleet.criador import construir_ferramentas


def cartao(nome, area, descricao, tags, skills=()):
    return {"name": nome, "description": descricao, "provider": {"organization": area}, "supportedInterfaces": [{"url": "http://x/"}],
            "skills": [{"id": nome, "name": nome, "description": descricao, "tags": tags},
                       *({"id": f"{nome}.{s}", "name": s, "description": s, "tags": []} for s in skills)]}


@pytest.fixture
def casa(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_HOME", str(tmp_path))
    monkeypatch.setenv("FLEET_EVENTS_BACKEND", "local")
    monkeypatch.setenv("FLEET_EVENTS_FILE", str(tmp_path / "events.csv"))
    cache_ficheiros.limpar()
    definicoes = [
        {"name": "saldos", "description": "DO FICHEIRO", "area": "Férias", "capabilities": ["do ficheiro"]},
        {"name": "contratos", "description": "DO FICHEIRO", "area": "Jurídico", "capabilities": ["do ficheiro"]},
        areas.definicao_principal("Férias", "Pedro"), areas.definicao_principal("Jurídico", "Pedro"),
    ]
    for d in definicoes:
        pasta = tmp_path / "agents" / d["name"]
        pasta.mkdir(parents=True)
        (pasta / "agent.yaml").write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
    cards = {c["name"]: c for c in [
        cartao("saldos", "Férias", "Do cartão: saldos", ["dias livres", TAG_INTERNO], ["marcar-dias"]),
        cartao("contratos", "Jurídico", "Do cartão: contratos", ["minutas", TAG_INTERNO]),
        cartao("principal_ferias", "Férias", "Encaminha", ["Férias", TAG_PRINCIPAL]),
        cartao("principal_juridico", "Jurídico", "Encaminha", ["Jurídico", TAG_PRINCIPAL]),
    ]}

    async def listar(stages="producao"):
        return [{"card": c, "stage": "producao"} for c in cards.values()]

    async def get_card(nome, stages="producao"):
        return cards.get(nome)

    monkeypatch.setattr(registry_client, "listar", listar)
    monkeypatch.setattr(registry_client, "get_card", get_card)
    yield SimpleNamespace(pasta=tmp_path, cards=cards)
    cache_ficheiros.limpar()


def contexto():
    return SimpleNamespace(state={}, invocation_id="inv-1", agent_name="principal_ferias", run_config=None)


async def _pelos_principais(casa):
    agente = FleetAgent(casa.pasta / "agents" / "principal_ferias", stage="producao")
    t = {f.__name__: f for f in agente.agent.tools if hasattr(f, "__name__")}
    return [await t["especialistas_da_area"](contexto()), await t["areas_da_organizacao"](contexto())]


async def _pela_rececao(casa):
    return await chat.areas_em_producao()


async def _pelo_criador(casa):
    t = {f.__name__: f for f in construir_ferramentas(None)}
    return [await t["procurar_agentes_parecidos"]("dias livres e minutas"),
            await t["verificar_sobreposicao"]("dias livres e minutas", "", ["minutas"])]


async def _pelos_processos(casa):
    return await arquiteto.ver_cartoes()


@pytest.mark.parametrize("procurar", [_pelos_principais, _pela_rececao, _pelo_criador, _pelos_processos])
async def test_quem_procura_agentes_ve_o_cartao_do_registo(casa, procurar):
    visto = str(await procurar(casa))
    assert "Do cartão: saldos" in visto and "Do cartão: contratos" in visto
    assert "do ficheiro" not in visto.lower()


@pytest.mark.parametrize("procurar", [_pelos_principais, _pela_rececao])
async def test_quem_nao_esta_no_registo_nao_se_encontra_num_pedido(casa, procurar):
    casa.cards.clear()  # os ficheiros continuam lá
    visto = str(await procurar(casa))
    assert "saldos" not in visto and "contratos" not in visto


async def test_as_skills_do_cartao_tambem_contam(casa):
    [ferias, _] = await chat.areas_em_producao()
    assert "marcar-dias" in ferias["palavras_chave"]


async def test_a_rececao_do_email_procura_como_a_do_chat(casa):
    casa.cards.clear()
    assert await gatilhos.rececao() is None


async def test_o_principal_so_chama_quem_viu_no_registo(casa):
    agente = FleetAgent(casa.pasta / "agents" / "principal_ferias", stage="producao")
    t = {f.__name__: f for f in agente.agent.tools if hasattr(f, "__name__")}
    ctx = contexto()
    assert "name is not enough" in (await t["call_agent"]("saldos", "x", ctx))["error"]
    await t["especialistas_da_area"](ctx)
    assert "name is not enough" not in str(await t["call_agent"]("saldos", "x", ctx))  # já chega à chamada


def test_o_codigo_dos_pedidos_nao_le_as_definicoes_dos_agentes():
    """a2a_tools, chat e gatilhos tratam pedidos: não podem listar os ficheiros dos agentes."""
    proibido = {("ciclo", "listar"), ("areas", "especialistas"), ("areas", "principal_da_area"),
                ("areas", "nome_principal"), ("areas", "resumo_especialista"), ("cartoes", "gerados")}
    pasta = Path(inspect.getfile(fleet)).parent
    for modulo in ("a2a_tools", "chat", "gatilhos"):
        arvore = ast.parse((pasta / f"{modulo}.py").read_text(encoding="utf-8"))
        usos = {(n.value.id, n.attr) for n in ast.walk(arvore)
                if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}
        assert not usos & proibido, modulo
