"""Processos, fase 3: executar em teste, passo a passo, com pausas, recusas e nada escrito a sério."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from google.genai import types
from test_construcao import Modelo
from test_processos import _muda_passo, _resposta, admissao, casa, completa  # noqa: F401  (casa é uma fixture)

from fleet import a2a_tools, caminhos, ciclo, execucao, pendentes, processos, registry_client
from fleet.agent_card import TAG_PRINCIPAL
from fleet.builder import FleetAgent
from fleet.catalogo import altera_dados

NOME = "admissao_de_um_colaborador"


def cartao(nome, area="", tags=()):
    return {"name": nome, "description": nome, "provider": {"organization": area}, "supportedInterfaces": [{"url": "http://x/"}],
            "skills": [{"id": nome, "name": nome, "description": nome, "tags": list(tags)}]}


@pytest.fixture
def mundo(casa, monkeypatch):  # noqa: F811
    """O processo do exemplo, em teste, com um registo e uns agentes falsos; a execução é a real."""
    monkeypatch.setenv("FLEET_EVENTS_FILE", str(casa / "events.csv"))
    m = SimpleNamespace(pedidos=[], respostas={}, porta=None, casa=casa)
    m.cards = {n: cartao(n) for n in ("admissao_colaboradores", "contratos_trabalho", "registo_salarial", "contas_acessos", "saldos_ferias")}

    async def get_card(nome, stages):
        assert stages == "teste,producao"
        return m.cards.get(nome)

    async def listar(stages):
        return [{"card": c, "stage": "teste"} for c in m.cards.values()]

    async def enviar(card, request):
        meta, texto = dict(request.metadata), request.message.parts[0].text
        n = int(meta["passo"])
        m.pedidos.append(SimpleNamespace(passo=n, agente=card["name"], meta=meta, texto=texto))
        if m.porta:
            await m.porta.wait()
        r = m.respostas.get(n, [])
        r = r.pop(0) if r else f"Feito o passo {n}.\nRESULT: DONE"
        if isinstance(r, Exception):
            raise r
        return r, "ctx"

    monkeypatch.setattr(registry_client, "get_card", get_card)
    monkeypatch.setattr(registry_client, "listar", listar)
    monkeypatch.setattr(execucao, "enviar", enviar)
    p = completa(admissao())
    p = {**p, "nome": NOME, "criado": "", "alterado": "", "historico": [], "conversa": []}
    p["aceite"] = {"assinatura": processos.assinatura(p), "por": "Pedro", "em": ""}
    p["em_teste"] = {"por": "Pedro", "em": ""}
    processos.gravar(p)
    return m


async def assentar(id_):
    """Espera que não haja nenhum agente a trabalhar."""
    for _ in range(200):
        await asyncio.sleep(0)
        if execucao.estado(execucao.ler(id_)) != execucao.EM_CURSO:
            return execucao.para_portal(id_)
    raise AssertionError("não parou")


def estados(r):
    return {p["numero"]: p["estado"] for p in r["passos"]}


def passo(r, n):
    return next(p for p in r["passos"] if p["numero"] == n)


async def decidir(id_, n, acao, nota="", por="Ana", para=0):
    execucao.decidir(id_, n, acao, por, nota, passo(execucao.ler(id_), n)["versao"], para)
    return await assentar(id_)


async def ate_ao_diretor():
    id_ = execucao.comecar(NOME, "Admitir a Maria Inventada", "Pedro", 0)
    return id_, await assentar(id_)


async def test_corre_por_ordem_e_para_em_quem_decide(mundo):
    id_, r = await ate_ao_diretor()
    assert [(p.passo, p.agente) for p in mundo.pedidos] == [(1, "admissao_colaboradores"), (2, "contratos_trabalho")]
    assert r["estado"] == "em_pausa" and estados(r) == {1: "feito", 2: "feito", 3: "pessoa", **dict.fromkeys(range(4, 10), "espera")}
    assert "Admitir a Maria Inventada" in mundo.pedidos[1].texto and "Feito o passo 1." in mundo.pedidos[1].texto
    assert {k: mundo.pedidos[0].meta[k] for k in ("simular", "process_id", "passo")} == {"simular": "1", "process_id": id_, "passo": "1"}
    [aviso] = [a for a in pendentes.requisitos_em_falta() if a["tipo"] == "execucao"]
    assert aviso["responsavel"] == "Diretor de RH" and aviso["ligacao"] == f"#execucoes/{id_}" and "Autorizar" in aviso["detalhe"]

    r = await decidir(id_, 3, "aprovar", "pode começar em março")
    # Depois da assinatura (4), os passos 5, 7 e 8 correm a par; o 6 é de uma pessoa e o 9 espera por todos.
    assert {p.passo for p in mundo.pedidos} == {1, 2, 4, 5, 7, 8} and estados(r)[6] == "pessoa" and estados(r)[9] == "espera"
    assert "pode começar em março" in next(p for p in mundo.pedidos if p.passo == 4).texto
    assert "saldo-inicial-ferias" in next(p for p in mundo.pedidos if p.passo == 8).texto
    r = await decidir(id_, 6, "aprovar")
    assert r["estado"] == "acabada" and set(estados(r).values()) == {"feito"} and r["caso"]["esperado"] == "Chega ao fim"
    assert not [a for a in pendentes.requisitos_em_falta() if a["tipo"] == "execucao"]


async def test_uma_recusa_volta_ao_passo_combinado_com_o_motivo(mundo):
    id_, r = await ate_ao_diretor()
    antiga = passo(r, 3)["versao"]
    with pytest.raises(execucao.NaoPode, match="Say why"):
        await decidir(id_, 3, "recusar")
    r = await decidir(id_, 3, "recusar", "o salário está errado")
    pedido = mundo.pedidos[-1]
    assert pedido.passo == 2 and "o salário está errado" in pedido.texto and "Your earlier answer" in pedido.texto
    assert estados(r)[1] == "feito" and estados(r)[3] == "pessoa"  # o contrato novo volta ao diretor
    # Uma página aberta antes não aprova o contrato novo sem o ver.
    with pytest.raises(execucao.NaoPode, match="changed in the meantime"):
        execucao.decidir(id_, 3, "aprovar", "Ana", "", antiga)


async def test_uma_recusa_sem_caminho_fica_para_o_dono(mundo):
    p = processos.ler(NOME)
    _muda_passo(3, se_recusar_volta_a=0, se_recusar="Termina e avisa o candidato")(p)
    p["aceite"]["assinatura"] = processos.assinatura(p)
    processos.gravar(p)
    id_, _ = await ate_ao_diretor()
    r = await decidir(id_, 3, "recusar", "não há orçamento")
    assert passo(r, 3)["estado"] == "recusado" and passo(r, 3)["acoes"] == ["voltar"] and "Termina e avisa" in passo(r, 3)["como"]
    r = await decidir(id_, 3, "voltar", "propor meio tempo", para=1)
    assert mundo.pedidos[-2].passo == 1 and "propor meio tempo" in mundo.pedidos[-2].texto and estados(r)[3] == "pessoa"
    r = await decidir(id_, 3, "recusar", "não")
    execucao.parar(id_, "Pedro", "sem orçamento")
    assert execucao.para_portal(id_)["estado"] == "parada" and not execucao.pendentes()
    with pytest.raises(execucao.NaoPode, match="over"):
        await decidir(id_, 3, "voltar", "x", para=1)


async def test_um_agente_pode_ficar_a_espera_de_uma_resposta(mundo):
    mundo.respostas[1] = ["Pedi os documentos por email.\n**RESULT: WAITING FOR the candidate's documents**"]
    id_, r = await ate_ao_diretor()
    assert estados(r)[1] == "resposta" and estados(r)[2] == "espera" and "the candidate's documents" in passo(r, 1)["como"]
    r = await decidir(id_, 1, "responder", "Seguem em anexo")
    pedido = mundo.pedidos[1]
    assert pedido.passo == 1 and "Seguem em anexo" in pedido.texto and "Pedi os documentos por email." in pedido.texto
    assert estados(r)[3] == "pessoa"


async def test_falhas_e_respostas_sem_conclusao_vao_a_uma_pessoa(mundo):
    mundo.respostas[1] = [RuntimeError("timeout"), "Acho que sim.", "Não consigo.\nRESULT: FAILED no template"]
    id_, r = await ate_ao_diretor()
    assert estados(r)[1] == "falhou" and "timeout" in passo(r, 1)["como"]
    r = await decidir(id_, 1, "repetir")
    assert "check if it was already done" in mundo.pedidos[-1].texto and estados(r)[1] == "verificar"
    r = await decidir(id_, 1, "repetir", "diz se acabaste")
    assert estados(r)[1] == "falhou" and passo(r, 1)["como"] == "no template"
    r = await decidir(id_, 1, "feito", "Recebi tudo em papel")
    assert "Recebi tudo em papel" in mundo.pedidos[-1].texto and estados(r)[3] == "pessoa"


async def test_se_o_agente_ja_nao_estiver_no_registo_procura_se_pela_area(mundo):
    del mundo.cards["contratos_trabalho"]
    mundo.cards["principal_juridico"] = cartao("principal_juridico", "Jurídico laboral", [TAG_PRINCIPAL])
    id_, r = await ate_ao_diretor()
    assert mundo.pedidos[-1].agente == "principal_juridico" and passo(r, 2)["feito_por"] == "principal_juridico"
    del mundo.cards["principal_juridico"]
    id_, r = await ate_ao_diretor()
    assert estados(r)[2] == "falhou" and "no longer in the registry" in passo(r, 2)["como"]


async def test_o_que_corre_sobrevive_a_um_reinicio(mundo):
    mundo.porta = asyncio.Event()
    id_ = execucao.comecar(NOME, "Admitir", "Pedro")
    await asyncio.sleep(0.01)
    velha = passo(execucao.ler(id_), 1)["versao"]
    execucao.retomar()  # o portal arrancou outra vez
    await asyncio.sleep(0.01)
    assert passo(execucao.ler(id_), 1)["versao"] != velha and "platform restarted" in mundo.pedidos[-1].texto
    mundo.porta.set()  # chegam as duas respostas: só conta a do pedido novo
    r = await assentar(id_)
    assert estados(r)[3] == "pessoa" and [p.passo for p in mundo.pedidos] == [1, 1, 2]


async def test_parar_ou_apagar_a_meio_ignora_o_que_ainda_venha(mundo):
    mundo.porta = asyncio.Event()
    a, b = (execucao.comecar(NOME, "Admitir", "Pedro") for _ in range(2))
    await asyncio.sleep(0.01)
    execucao.parar(a, "Pedro", "engano")
    execucao._ficheiro(b).unlink()
    mundo.porta.set()
    await asyncio.sleep(0.01)
    assert estados(execucao.ler(a))[2] == "espera" and len(mundo.pedidos) == 2 and not execucao._tarefas
    execucao.apagar_de(NOME)
    assert execucao.todas() == []


async def test_se_o_processo_sair_de_teste_os_passos_param(mundo):
    id_, _ = await ate_ao_diretor()
    p = processos.ler(NOME)
    del p["em_teste"]
    processos.gravar(p)
    r = await decidir(id_, 3, "aprovar")
    assert estados(r)[4] == "falhou" and "no longer in testing" in passo(r, 4)["como"]
    with pytest.raises(execucao.NaoPode, match="isn't in testing"):
        execucao.comecar(NOME, "outra", "Pedro")


async def test_pelo_portal(mundo):
    from fleet.portal import create_app

    app = create_app(SimpleNamespace(instancias={}, erros={}, registry_url=""), Modelo(propostas=[], pedidos=[]))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://p") as c:
        assert (await c.post(f"/api/processos/{NOME}/executar", json={"por": "", "pedido": "x"})).status_code == 409
        id_ = (await c.post(f"/api/processos/{NOME}/executar", json={"por": "Pedro", "pedido": "Admitir", "caso": 1})).json()["id"]
        r = await assentar(id_)
        corpo = {"acao": "aprovar", "por": "Ana", "versao": passo(r, 3)["versao"]}
        assert (await c.post(f"/api/execucoes/{id_}/passos/3", json={**corpo, "versao": "velha"})).status_code == 409
        assert (await c.post(f"/api/execucoes/{id_}/passos/3", json={**corpo, "acao": "voar"})).status_code == 400
        assert (await c.post(f"/api/execucoes/{id_}/passos/3", json=corpo)).status_code == 200
        await assentar(id_)
        [e] = (await c.get(f"/api/processos/{NOME}/execucoes")).json()["execucoes"]
        assert e["feitos"] == 7 and e["agora"] == ["6. Comunicar à Segurança Social"]
        assert (await c.post(f"/api/execucoes/{id_}/parar", json={"por": "Pedro", "motivo": "chega"})).json()["estado"] == "parada"
        assert (await c.get("/api/execucoes/proc-000000000000")).status_code == 404
        assert (await c.get("/api/execucoes/..%2Fsegredo")).status_code == 404


@pytest.mark.parametrize("texto,novo,detalhe", [
    ("Está.\n\nRESULT: DONE", "feito", ""),
    ("Está.\n`result: done`\n", "feito", ""),
    ("RESULT: DONE\nAfinal não.\nRESULT: WAITING FOR the director.", "resposta", "the director."),
    ("RESULT: FAILED: no access", "falhou", "no access"),
    ("The RESULT: DONE line is missing here", "verificar", "The agent didn't say whether the step is finished."),
])
def test_interpretar(texto, novo, detalhe):
    r = execucao.interpretar(texto)
    assert r[:2] == (novo, detalhe) and ("RESULT" not in r[2] or novo in ("verificar", "resposta"))


# --- nada se escreve ------------------------------------------------------------------
def pedido(**meta):
    return SimpleNamespace(custom_metadata={"a2a_metadata": meta})


def test_o_que_segue_nas_chamadas_entre_agentes():
    from fleet.process import que_segue

    assert que_segue(None, False, False) == {} and que_segue(None, True, False) == {"simular": "1"}
    assert que_segue(pedido(simular="1", passo="2"), False, False) == {"simular": "1", "consulta": "1"}
    assert que_segue(pedido(simular="1", passo="2"), False, True) == {"simular": "1", "passo": "2"}  # o principal só encaminha
    assert que_segue(pedido(consulta="1"), False, True) == {"consulta": "1"}


async def test_a_copia_de_producao_simula_e_quem_ajuda_nao_altera(casa, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FLEET_EVENTS_FILE", str(casa / "events.csv"))
    assert altera_dados("acrescentar_linha_ferias") and altera_dados("enviar_email")
    assert not altera_dados("ler_ferias") and not altera_dados("find_agents")
    agente = FleetAgent(casa / "agents" / "saldos_ferias", stage="producao")

    def usar(nome, **meta):
        ctx = SimpleNamespace(state={}, run_config=pedido(**meta), agent_name="saldos_ferias")
        return agente._before_tool(SimpleNamespace(name=nome), {"separador": "Saldos"}, ctx)

    assert usar("acrescentar_linha_ferias") is None  # um pedido a sério, em produção
    assert usar("acrescentar_linha_ferias", simular="1", passo="8")["status"] == "simulado"
    assert usar("registar_sem_dono", simular="1")["status"] == "simulado"
    assert usar("ler_ferias", simular="1", consulta="1") is None
    r = usar("acrescentar_linha_ferias", simular="1", consulta="1")
    assert r["status"] == "error" and "not change data" in r["error"]
    assert agente.agent.before_tool_callback == agente._before_tool


async def test_uma_chamada_de_um_agente_em_teste_leva_o_aviso(monkeypatch, casa):  # noqa: F811
    enviados = []

    async def get_card(nome, stages):
        return cartao(nome)

    async def enviar(card, request):
        enviados.append(dict(request.metadata))
        return "ok", None

    monkeypatch.setattr(registry_client, "get_card", get_card)
    monkeypatch.setattr(a2a_tools, "enviar", enviar)
    monkeypatch.setattr(caminhos, "referencia", lambda *a: {"preferencial": True})
    for stage in ("teste", "producao"):
        _, call, _ = a2a_tools.make_a2a_tools(stage)
        await call("b", "x", SimpleNamespace(state={}, invocation_id="1", agent_name="a", run_config=pedido(passo="3")))
    assert enviados[0]["simular"] == "1" and enviados[0]["consulta"] == "1" and "simular" not in enviados[1]


def test_apagar_o_processo_apaga_as_execucoes(casa):  # noqa: F811
    from fleet import construcao

    p = {**completa(admissao()), "nome": NOME, "criado": "", "alterado": "", "historico": [], "conversa": []}
    processos.gravar(p)
    ex = {"id": "proc-0123456789ab", "processo": NOME, "em": "", "passos": [], "historico": []}
    execucao.gravar(ex)
    construcao.apagar(NOME)
    assert execucao.todas() == [] and ciclo.listar()
    assert json.dumps(_resposta(types.Part(text="x")).content.parts[0].text)
