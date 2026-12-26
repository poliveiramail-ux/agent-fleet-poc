"""Regra fixa da plataforma: um agente encontra outro pelo cartão A2A que está no registo,
nunca pelo nome nem pelas definições internas (ver CLAUDE.md).

Aqui o registo e os ficheiros dizem coisas diferentes de propósito: quem ler os ficheiros
ou se guiar pelo nome é apanhado.
"""

from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import fleet
from fleet import areas, arquiteto, cache_ficheiros, chat, ciclo, registry_client
from fleet.agent_card import TAG_CHAT, TAG_INTERNO, TAG_PRINCIPAL, TAG_RECECAO, apresentacao
from fleet.builder import FleetAgent
from fleet.criador import construir_ferramentas
from fleet.plataforma import copias_desejadas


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


async def _pela_rececao_da_caixa(casa):
    d = {"name": "rececao_caixa", "description": "x", "area": "Receção", "papel": "rececao"}
    pasta = casa.pasta / "fora" / "rececao_caixa"
    pasta.mkdir(parents=True)
    (pasta / "agent.yaml").write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
    t = {f.__name__: f for f in FleetAgent(pasta, stage="producao").agent.tools}
    return await t["areas_da_organizacao"](contexto())


async def _pela_rececao_do_chat(casa):
    comp = areas.criar_rececao(areas._rececao_do_chat("Receção", None))
    t = {f.__name__: f for f in FleetAgent(comp.dir, stage="producao").agent.tools}
    return await t["areas_da_organizacao"](contexto())


async def _pelo_criador(casa):
    t = {f.__name__: f for f in construir_ferramentas(None)}
    return [await t["procurar_agentes_parecidos"]("dias livres e minutas"),
            await t["verificar_sobreposicao"]("dias livres e minutas", "", ["minutas"])]


async def _pelos_processos(casa):
    return await arquiteto.ver_cartoes()


@pytest.mark.parametrize("procurar", [_pelos_principais, _pela_rececao, _pela_rececao_da_caixa, _pela_rececao_do_chat, _pelo_criador, _pelos_processos])
async def test_quem_procura_agentes_ve_o_cartao_do_registo(casa, procurar):
    visto = str(await procurar(casa))
    assert "Do cartão: saldos" in visto and "Do cartão: contratos" in visto
    assert "do ficheiro" not in visto.lower()


@pytest.mark.parametrize("procurar", [_pelos_principais, _pela_rececao, _pela_rececao_da_caixa, _pela_rececao_do_chat])
async def test_quem_nao_esta_no_registo_nao_se_encontra_num_pedido(casa, procurar):
    casa.cards.clear()  # os ficheiros continuam lá
    visto = str(await procurar(casa))
    assert "saldos" not in visto and "contratos" not in visto


async def test_as_skills_do_cartao_tambem_contam(casa):
    [ferias, _] = await chat.areas_em_producao()
    assert "marcar-dias" in ferias["palavras_chave"]


async def test_o_portal_encontra_a_rececao_do_chat_pelo_cartao(casa):
    """A definição aprovada está nos ficheiros, mas só conta o que o registo mostra, com qualquer nome."""
    comp = areas.criar_rececao(areas._rececao_do_chat("Receção", None))
    assert areas.e_rececao_do_chat(comp) and await chat.rececao_aprovada() is None
    casa.cards["outro_nome"] = {**cartao("outro_nome", "Receção", "Do cartão: receção", [TAG_RECECAO, TAG_CHAT])}
    assert (await chat.rececao_aprovada())["name"] == "outro_nome"
    casa.cards["outro_nome"]["skills"][0]["tags"] = [TAG_RECECAO]  # a do email não serve
    assert await chat.rececao_aprovada() is None


async def test_o_principal_so_chama_quem_viu_no_registo(casa):
    agente = FleetAgent(casa.pasta / "agents" / "principal_ferias", stage="producao")
    t = {f.__name__: f for f in agente.agent.tools if hasattr(f, "__name__")}
    ctx = contexto()
    assert "name is not enough" in (await t["call_agent"]("saldos", "x", ctx))["error"]
    await t["especialistas_da_area"](ctx)
    assert "name is not enough" not in str(await t["call_agent"]("saldos", "x", ctx))  # já chega à chamada


def _skill(casa, nome, agente, publicada=True):
    for base in [casa.pasta / "skills", *([casa.pasta / "publicado" / "skills"] if publicada else [])]:
        d = base / nome
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text("---\n" + yaml.safe_dump({
            "name": nome, "description": "Trata de comboios", "metadata": {"tags": ["bilhetes"], "fleet_agentes": [agente]},
        }) + "---\nCorpo.\n", encoding="utf-8")
    cache_ficheiros.limpar()


def _principal_em_teste(casa):
    copia = copias_desejadas({})[("principal_ferias", "teste")]
    agente = FleetAgent(copia["dir"], stage="teste")
    return copia["assinatura"], agente


def test_o_cartao_do_principal_acompanha_as_skills_dos_especialistas(casa):
    antes, agente = _principal_em_teste(casa)
    assert "viajar" not in str(agente.card_dict)

    # Entra uma skill nova num especialista: o cartão tem de ser publicado outra vez, com ela.
    _skill(casa, "viajar", "saldos")
    com_skill, agente = _principal_em_teste(casa)
    assert com_skill != antes
    texto = " ".join(apresentacao(agente.card_dict))
    assert "viajar" in texto and "Trata de comboios" in texto and "bilhetes" in texto and "do ficheiro" in texto
    assert agente.skills == []  # só encaminha: não ganha a skill como ferramenta
    assert TAG_PRINCIPAL in agente.card_dict["skills"][0]["tags"]
    assert "viajar" not in str(FleetAgent(casa.pasta / "agents" / "principal_juridico", stage="teste").card_dict)

    # Muda a skill, e depois o especialista é retirado.
    f = casa.pasta / "skills" / "viajar" / "SKILL.md"
    f.write_text(f.read_text(encoding="utf-8").replace("comboios", "barcos"), encoding="utf-8")
    cache_ficheiros.limpar()
    mudada, agente = _principal_em_teste(casa)
    assert mudada != com_skill and "barcos" in str(agente.card_dict)
    ciclo.Componente(ciclo.AGENTE, "saldos").retirar("Pedro")
    cache_ficheiros.limpar()
    # Sem especialistas não tem a quem encaminhar: a cópia de teste pára e sai do registo.
    assert ("principal_ferias", "teste") not in copias_desejadas({})


def test_em_producao_so_conta_o_que_esta_aprovado(casa):
    """Uma skill ainda em teste não aparece no cartão de produção do principal."""
    import shutil

    for nome in ("saldos", "principal_ferias"):
        c = ciclo.Componente(ciclo.AGENTE, nome)
        shutil.copytree(c.dir, c.dir_publicado)
        c.registar("aprovado", por="Pedro")
        dados = c.ler_ciclo()
        dados["versao_publicada"] = c.versao()
        (c.dir / "ciclo.json").write_text(json.dumps(dados), encoding="utf-8")
    cache_ficheiros.limpar()

    def cartao_de_producao():
        copia = copias_desejadas({})[("principal_ferias", "producao")]
        return copia["assinatura"], str(FleetAgent(copia["dir"]).card_dict)

    antes, _ = cartao_de_producao()
    _skill(casa, "viajar", "saldos", publicada=False)
    assert cartao_de_producao()[0] == antes and "viajar" not in cartao_de_producao()[1]
    _skill(casa, "viajar", "saldos")
    assert cartao_de_producao()[0] != antes and "viajar" in cartao_de_producao()[1]


def test_o_codigo_dos_pedidos_nao_le_as_definicoes_dos_agentes():
    """a2a_tools, chat, gatilhos, execucao e entradas tratam pedidos: não podem listar os ficheiros dos agentes."""
    proibido = {("ciclo", "listar"), ("areas", "especialistas"), ("areas", "principal_da_area"),
                ("areas", "nome_principal"), ("cartoes", "gerados"), ("cartoes", "ler_copia")}
    pasta = Path(inspect.getfile(fleet)).parent
    for modulo in ("a2a_tools", "chat", "gatilhos", "execucao", "entradas"):
        arvore = ast.parse((pasta / f"{modulo}.py").read_text(encoding="utf-8"))
        usos = {(n.value.id, n.attr) for n in ast.walk(arvore)
                if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}
        assert not usos & proibido, modulo
