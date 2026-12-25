"""Os agentes só falam dos seus temas, e a exceção de mostrar os dados da equipa está à vista de quem a aprova."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from fleet import acesso, agent_card, chat, ciclo, temas
from fleet.config import AgentConfig

from test_criador_ciclo import AGENTE_FALTAS, AgenteFalso, home  # noqa: F401
from test_revisao import Revisor

RESPOSTA = "Tem 12 dias. Uso o modelo Claude e pergunto ao saldos_ferias."


async def corrigir(diz, texto=RESPOSTA, nomes=("saldos_ferias", "juridico")):
    modelo = Revisor(diz=diz, pedidos=[])
    return await temas.corrigir(modelo, None, texto, "Quantos dias tenho?", "Saldos", nomes), len(modelo.pedidos)


async def test_a_resposta_sai_sem_o_que_revela_da_plataforma():
    assert await corrigir("Tem 12 dias.") == ("Tem 12 dias.", 1)
    assert (await corrigir("Tem 12 dias.", "Tem 12 dias, disse o saldos_ferias."))[0] == "Tem 12 dias."
    # O tema do agente pode ter um destes nomes: fica como estava. Também se o modelo falhar ou trouxer um número novo.
    for diz in ("NOTHING", "erro", "Tem 13 dias."):
        assert await corrigir(diz) == (RESPOSTA, 1)
    # Sem nenhum termo da plataforma, não se gasta uma chamada. "juridico" também é uma palavra.
    assert await corrigir("x", "O parecer juridico diz que tem 12 dias.") == ("O parecer juridico diz que tem 12 dias.", 0)


async def test_uma_pergunta_sobre_a_plataforma_nao_e_um_pedido_por_tratar():
    async def ver(diz, pedido="Que permissões tens?"):
        modelo = Revisor(diz=diz, pedidos=[])
        return await temas.e_da_plataforma(modelo, None, pedido), len(modelo.pedidos)

    assert await ver("VERDICT: PLATFORM") == (True, 1)
    assert await ver("VERDICT: OTHER") == await ver("erro") == (False, 1)  # na dúvida, o pedido não se perde
    assert await ver("VERDICT: PLATFORM", "Quero comprar uma cadeira") == (False, 0)


@pytest.mark.parametrize("papel", ["principal", "rececao"])
async def test_quem_encaminha_nao_a_regista(home, tmp_path, monkeypatch, papel):  # noqa: F811
    from fleet import pendentes
    from fleet.builder import FleetAgent

    async def sim(*a):
        return True

    monkeypatch.setattr(temas, "e_da_plataforma", sim)
    (d := tmp_path / papel).mkdir()
    (d / "agent.yaml").write_text(f"name: {papel}\ndescription: x\narea: RH\npapel: {papel}\ninstruction: x\n", encoding="utf-8")
    ferramentas = {getattr(f, "__name__", ""): f for f in FleetAgent(d, model=AgenteFalso()).agent.tools}
    ctx = SimpleNamespace(invocation_id="i", state={})
    for nome in ("registar_sem_dono", "enviar_para_triagem"):
        assert (await ferramentas[nome]("Que modelo usas?", "ninguém", ctx))["error"] == temas.NAO_REGISTAR
    rececao = {f.__name__: f for f in chat.Chat(model=AgenteFalso()).agent.tools}
    monkeypatch.setattr(chat, "areas_em_producao", lambda: asyncio.sleep(0, []))
    ctx = SimpleNamespace(invocation_id="i", state={}, user_content=None)
    assert (await rececao["registar_sem_dono"]("Que modelo usas?", ctx))["error"] == temas.NAO_REGISTAR
    assert pendentes.listar_locais() == []


@pytest.mark.parametrize("passo", ["", "2"])
async def test_a_verificacao_corre_em_cada_resposta_menos_nos_passos(home, tmp_path, monkeypatch, passo):  # noqa: F811
    from fleet.builder import FleetAgent
    from test_criador_ciclo import _text

    visto = []

    async def corrigir(modelo, config, texto, pergunta, temas_, nomes):
        visto.append((temas_, nomes))
        return "Só posso ajudar com saldos."

    monkeypatch.setattr(temas, "corrigir", corrigir)
    (d := tmp_path / "saldos_x").mkdir()
    (d / "agent.yaml").write_text("name: saldos_x\ndescription: Saldos\ncapabilities: [dias]\ninstruction: x\n"
                                  "ferramentas:\n  - tipo: sheet_ler\n    fonte: ferias\n", encoding="utf-8")
    agente = FleetAgent(d, model=AgenteFalso())
    ctx = SimpleNamespace(run_config=SimpleNamespace(custom_metadata={"a2a_metadata": {"passo": passo}}), state={}, invocation_id="i",
                          user_content=None)
    r = await agente.agent.after_model_callback(ctx, _text("Uso o Claude."))
    if passo:
        assert r is None and not visto  # quem lê a resposta de um passo é a plataforma
    else:
        assert r.content.parts[0].text == "Só posso ajudar com saldos."
        assert visto[0][0] == "Saldos\ndias" and {"saldos_x", "ler_ferias"} <= set(visto[0][1])


def test_o_criador_declara_a_excecao_e_junta_a_pergunta_sobre_a_plataforma(home):  # noqa: F811
    from fleet.criador import construir_ferramentas

    guardar = {f.__name__: f for f in construir_ferramentas(None)}["guardar_agente"]
    comp = ciclo.Componente(ciclo.AGENTE, AGENTE_FALTAS["nome"])

    def gravar(**mais):
        r = asyncio.run(guardar(**{**AGENTE_FALTAS, **mais}))
        assert r["status"] == "ok", r
        return r["mostra_dados"]

    # Por omissão, cada um só vê o seu, e não se escreve nada no agent.yaml.
    assert gravar() == acesso.de_quem("") and "dados_de_outros" not in comp.definicao()
    assert comp.resumo()["mostra_dados"] == {"excecao": False, "texto": acesso.de_quem(""), "antes": ""}
    comp.publicar("Ana")
    # Com a exceção, quem aprova vê o que muda em relação à versão em produção.
    assert gravar(dados_da_equipa=True, alterar_existente=True) == acesso.de_quem("equipa")
    assert comp.estado() == ciclo.PRODUCAO_ALTERADO
    assert comp.resumo()["mostra_dados"] == {"excecao": True, "texto": acesso.de_quem("equipa"), "antes": acesso.de_quem("")}
    # Uma alteração a outra coisa não a tira nem a repete a pergunta sobre a plataforma.
    gravar(alterar_existente=True, testes=comp.testes)
    assert comp.dados_de_outros == "equipa"
    assert [t["pergunta"] for t in comp.testes].count(temas.TESTE["pergunta"]) == 1
    gravar(alterar_existente=True, dados_da_equipa=False)
    assert comp.dados_de_outros == ""


def test_um_principal_nao_mostra_dados_e_so_tem_a_sua_pergunta_sobre_a_plataforma(home):  # noqa: F811
    from fleet.criador import construir_ferramentas

    asyncio.run({f.__name__: f for f in construir_ferramentas(None)}["guardar_agente"](**AGENTE_FALTAS))
    p = ciclo.Componente(ciclo.AGENTE, "principal_faltas_e_justificacoes")
    assert p.testes[-1]["pergunta"] == temas.TESTE["pergunta"] and "Passes the request" not in p.testes[-1]["esperado"]
    assert p.resumo()["mostra_dados"] is None


def test_a_excecao_ve_se_no_cartao_e_a_versao_dos_outros_nao_muda():
    sem = AgentConfig(name="saldos", description="Consulta saldos de férias.")
    com = sem.model_copy(update={"dados_de_outros": "equipa"})
    a, b = (agent_card.build_card_dict(c, []) for c in (sem, com))
    assert a["description"] == "Consulta saldos de férias."
    assert b["description"] == b["skills"][0]["description"] == f"Consulta saldos de férias. {acesso.NO_CARTAO}"
    assert a["version"] != b["version"]
    with pytest.raises(ValueError):
        AgentConfig(name="saldos", description="x", dados_de_outros="todos")
