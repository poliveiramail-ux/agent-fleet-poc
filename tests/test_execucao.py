"""Processos, fase 3: executar em teste, passo a passo, com pausas, recusas e nada escrito a sério."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest
from google.genai import types
from test_construcao import Modelo
from test_processos import _muda_passo, _resposta, admissao, casa, completa  # noqa: F401  (casa é uma fixture)

from fleet import a2a_tools, aprovadores, caminhos, ciclo, events, execucao, pendentes, prazos, processos, registry_client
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
    monkeypatch.setattr(execucao, "ESPERA_ENTRE_TENTATIVAS", (0, 0))
    m = SimpleNamespace(pedidos=[], respostas={}, porta=None, casa=casa, stages="teste,producao")
    m.cards = {n: cartao(n) for n in ("admissao_colaboradores", "contratos_trabalho", "registo_salarial", "contas_acessos", "saldos_ferias")}
    m.cards["saldos_ferias"]["skills"].append({"name": "saldo-inicial-ferias", "tags": ["x"]})

    async def get_card(nome, stages):
        assert stages == m.stages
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
        if r.startswith("(sem usar ferramentas) "):
            return r.split(") ", 1)[1], "ctx"
        execucao.marcar_acao(meta["process_id"], n)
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
    for _ in range(2000):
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
    assert f"asks for it): {id_}\nToday: {ciclo.agora()[:10]}" in mundo.pedidos[0].texto  # para o que se regista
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


async def test_uma_recusa_nao_perde_o_que_ja_se_respondeu(mundo):
    mundo.respostas[2] = ["RESULT: WAITING FOR the start date"]
    id_, r = await ate_ao_diretor()
    assert estados(r)[2] == "resposta"
    r = await decidir(id_, 2, "responder", "começa a 4 de janeiro")
    for motivo in ("o salário está errado", "falta o horário"):  # também à segunda
        r = await decidir(id_, 3, "recusar", motivo)
        pedido = mundo.pedidos[-1]
        assert pedido.passo == 2 and motivo in pedido.texto and pedido.texto.count("começa a 4 de janeiro") == 1
        assert "don't ask for it again" in pedido.texto and estados(r)[3] == "pessoa"


async def test_o_que_se_respondeu_a_um_passo_chega_aos_seguintes(mundo):
    mundo.respostas[1] = ["RESULT: MISSING the email", "Tudo certo.\nRESULT: DONE"]  # o resultado não repete o email
    id_, _ = await ate_ao_diretor()
    await decidir(id_, 1, "responder", "é maria@fora.pt")
    pedido = mundo.pedidos[-1]
    assert pedido.passo == 2 and "é maria@fora.pt" in pedido.texto and "Tudo certo." in pedido.texto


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
    assert execucao.para_portal(id_)["estado"] == "parada"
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
    nao = "Não consigo.\nRESULT: FAILED no template"
    mundo.respostas[1] = [*[RuntimeError("timeout")] * 3, "Acho que sim.", nao, nao]
    id_, r = await ate_ao_diretor()
    assert estados(r)[1] == "falhou" and "timeout" in passo(r, 1)["como"] and len(mundo.pedidos) == 3
    assert "check if it was already done" in mundo.pedidos[1].texto
    r = await decidir(id_, 1, "repetir")
    assert "check if it was already done" in mundo.pedidos[-1].texto and estados(r)[1] == "verificar"
    r = await decidir(id_, 1, "repetir", "diz se acabaste")
    assert estados(r)[1] == "falhou" and passo(r, 1)["como"] == "no template" and len(mundo.pedidos) == 6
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
    assert sum(h["passo"] == 2 and h["estado"] == "falhou" for h in r["historico"]) == 1  # repetir não resolvia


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

    async def usar(nome, **meta):
        ctx = SimpleNamespace(state={}, run_config=pedido(**meta), agent_name="saldos_ferias")
        return await agente._before_tool(SimpleNamespace(name=nome), {"separador": "Saldos"}, ctx)

    assert await usar("acrescentar_linha_ferias") is None  # um pedido a sério, em produção
    simulado = await usar("acrescentar_linha_ferias", simular="1", passo="8")
    assert simulado["status"] == "simulado" and "only simulated" in simulado["mensagem"]  # a de produção não tem outro aviso
    assert (await usar("registar_sem_dono", simular="1"))["status"] == "simulado"
    assert await usar("ler_ferias", simular="1", consulta="1") is None
    r = await usar("acrescentar_linha_ferias", simular="1", consulta="1")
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
    ex = {"id": "proc-0123456789ab", "processo": NOME, "stage": "teste", "em": "", "passos": [], "historico": []}
    execucao.gravar(ex)
    execucao.gravar({**ex, "id": "proc-0123456789ac", "stage": "producao", "fim": {}})
    with pytest.raises(construcao.NaoPode, match="still open"):
        construcao.apagar(NOME)
    execucao.gravar({**ex, "id": "proc-0123456789ac", "stage": "producao", "fim": {"em": "x"}})
    construcao.apagar(NOME)
    assert [e["stage"] for e in execucao.todas()] == ["producao"] and ciclo.listar()
    assert json.dumps(_resposta(types.Part(text="x")).content.parts[0].text)


# --- prazos, falhas simuladas, desistência e casos de teste ------------------------------------
@pytest.mark.parametrize("texto,lido", [
    ("2 dias úteis", (2, "util")), ("até 48 horas", (48, "hora")), ("1 week", (1, "semana")), ("Dois dias", (2, "dia")),
    ("3 working days", (3, "util")), ("30 min", (30, "minuto")), ("", None), ("o prazo legal", None), ("dia 5", None),
    ("2 dias úteis, ou 5 dias", None), ("1,5 dias", None), ("3 dias antes do início", None), ("0 dias", None),
])
def test_ler_um_prazo(texto, lido):
    assert prazos.duracao(texto) == lido


def test_os_dias_uteis_saltam_o_fim_de_semana():
    sexta = datetime(2026, 12, 18, 10, 0, tzinfo=prazos.LISBOA)
    assert [q.strftime("%a %H:%M") for _, q in prazos.avisos(sexta, "2 dias úteis")] == ["Mon 10:00", "Tue 10:00", "Wed 10:00"]
    sabado = datetime(2026, 12, 19, 15, 0, tzinfo=prazos.LISBOA)
    assert prazos.momento(sabado, "1 dia útil").strftime("%a %H:%M") == "Tue 00:00"
    assert prazos.momento(sabado, "1 dia").strftime("%a %H:%M") == "Sun 15:00"


def test_os_dias_uteis_saltam_os_feriados():
    vespera = datetime(2026, 12, 24, 10, 0, tzinfo=prazos.LISBOA)  # quinta; sexta é Natal
    assert prazos.momento(vespera, "1 dia útil").strftime("%d %H:%M") == "28 10:00"
    assert {d.strftime("%m-%d") for d in prazos.feriados(2027)} >= {"03-26", "03-28", "05-27", "04-25"}  # os da Páscoa também


async def test_sem_resposta_lembra_chama_o_suplente_e_depois_o_dono(mundo, monkeypatch):
    monkeypatch.setattr(aprovadores, "da_area", lambda a: {"area": a, "aprovador": "Rita", "suplente": "Rui"})
    id_, r = await ate_ao_diretor()

    def lista():
        return [(x["responsavel"], x["aviso"]) for x in execucao.pendentes()]

    assert lista() == [("Diretor de RH", "")] and "reminder" in passo(r, 3)["aviso"]["seguinte"]
    versao = passo(r, 3)["versao"]
    await decidir(id_, 3, "adiantar")
    assert lista() == [("Diretor de RH", "Reminder")]
    await decidir(id_, 3, "adiantar")
    assert lista() == [("Diretor de RH", "Overdue"), ("Substitute of Recrutamento (Rui)", "Overdue")]
    monkeypatch.setattr(aprovadores, "da_area", lambda a: {"area": a, "aprovador": "Rita", "suplente": ""})
    assert lista() == [("Diretor de RH", "Overdue"), (processos.DONO, "Overdue")]  # sem suplente
    monkeypatch.setattr(aprovadores, "da_area", lambda a: {"area": a, "aprovador": "Rita", "suplente": "Rui"})
    r = await decidir(id_, 3, "adiantar")
    assert [q for q, _ in lista()][-1] == processos.DONO and "adiantar" not in passo(r, 3)["acoes"]
    with pytest.raises(execucao.NaoPode, match="no more notices"):
        await decidir(id_, 3, "adiantar")
    # Nada se aprovou sozinho, e a decisão de quem já tinha a página aberta continua a valer.
    assert estados(r)[3] == "pessoa" and passo(r, 3)["versao"] == versao
    r = await decidir(id_, 3, "aprovar")
    assert estados(r)[4] == "feito" and all(not p.get("adiantado") for p in r["passos"])


async def test_simular_uma_falha(mundo):
    with pytest.raises(ValueError, match="done by an agent"):
        execucao.comecar(NOME, "Admitir", "Pedro", falhar=3)
    r = await assentar(execucao.comecar(NOME, "Admitir", "Pedro", falhar=2))
    assert estados(r)[3] == "pessoa" and "Simulated failure" in mundo.pedidos[-1].texto  # à segunda correu bem
    id_ = execucao.comecar(NOME, "Admitir", "Pedro", falhar=2, vezes="sempre")
    r = await assentar(id_)
    assert estados(r)[2] == "falhou" and mundo.pedidos[-1].passo == 1


async def test_parar_enquanto_espera_para_repetir(mundo, monkeypatch):
    monkeypatch.setattr(execucao, "ESPERA_ENTRE_TENTATIVAS", (0.05,))
    mundo.respostas[1] = [RuntimeError("timeout")]
    id_ = execucao.comecar(NOME, "Admitir", "Pedro")
    await asyncio.sleep(0.01)
    execucao.parar(id_, "Pedro", "engano")
    await asyncio.sleep(0.1)
    assert len(mundo.pedidos) == 1 and not execucao._tarefas


async def test_parar_a_meio_pergunta_o_que_se_desfez(mundo):
    id_, _ = await ate_ao_diretor()
    execucao.parar(id_, "Pedro", "o candidato desistiu")
    [aviso] = execucao.pendentes()
    assert aviso["responsavel"] == processos.DONO and "2 steps" in aviso["detalhe"]
    with pytest.raises(execucao.NaoPode, match="nothing to undo"):
        execucao.desfazer(id_, 3, "desfeito", "Ana")
    execucao.desfazer(id_, 1, "mantido", "Ana")
    execucao.desfazer(id_, 2, "desfeito", "Ana")
    assert not execucao.pendentes() and passo(execucao.ler(id_), 2)["desfazer"]["por"] == "Ana"


async def test_o_resultado_de_cada_caso_de_teste(mundo):
    id_, _ = await ate_ao_diretor()
    with pytest.raises(execucao.NaoPode, match="went differently"):
        execucao.avaliar(id_, False, "Pedro")
    execucao.avaliar(id_, True, "Pedro")
    p = processos.ler(NOME)
    assert [bool(c["veredicto"]) for c in execucao.casos(p)] == [True, False, False] and execucao.casos(p)[0]["execucao"] == id_
    _muda_passo(1, titulo="Outro")(p)  # o processo mudou: é preciso testar outra vez
    assert not any(c["veredicto"] for c in execucao.casos(p))
    sem_caso = execucao.comecar(NOME, "Admitir", "Pedro")
    with pytest.raises(execucao.NaoPode, match="test case"):
        execucao.avaliar(sem_caso, True, "Pedro")
    await assentar(sem_caso)


async def test_retirar_um_agente_avisa_os_processos_que_o_usam(mundo):
    from fleet import construcao

    assert processos.que_usam("agente", "saldos_ferias") == [
        {"nome": NOME, "titulo": "Admissão de um colaborador", "passos": [8], "em_producao": False}]
    assert processos.que_usam("skill", "saldo-inicial-ferias")[0]["passos"] == [8] and not processos.que_usam("agente", "outro")
    antes = construcao.pendentes()
    ciclo.Componente(ciclo.AGENTE, "saldos_ferias").retirar("Pedro", "teste")
    novos = [x for x in construcao.pendentes() if x not in antes]
    assert [(x["responsavel"], x["detalhe"]) for x in novos] == [(processos.DONO, "The agent saldos_ferias was retired")]


def test_o_registo_nao_leva_numeros_pessoais():
    f = events.sem_dados_pessoais
    assert f("NIF 123456789, IBAN PT50 0002 0123 1234 5678 9015 4 e PT50000201231234567890154.") == "NIF [NIF], IBAN [IBAN] e [IBAN]."
    assert f("NIF: 123 456 789; NISS 12345678901") == "NIF: [NIF]; NISS [NISS]"
    for igual in ("Telefone 912345678", "proc-123456789012", "Saldo de 22 dias em 2026-12-23", "FERIAS2026 TESTE"):
        assert f(igual) == igual


async def test_o_passo_nao_vai_a_uma_copia_sem_o_skill_novo(mundo):
    mundo.cards["saldos_ferias"]["skills"].pop()  # só a cópia de produção está no registo
    id_, _ = await ate_ao_diretor()
    r = await decidir(id_, 3, "aprovar")
    assert estados(r)[8] == "falhou" and "doesn't have the skill saldo-inicial-ferias" in passo(r, 8)["como"]
    assert not any(p.passo == 8 for p in mundo.pedidos)


def test_um_skill_retirado_ja_nao_da_ferramentas_ao_agente(casa):  # noqa: F811
    from fleet.plataforma import copia_atual

    d = casa / "skills" / "antigo"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\nname: antigo\ndescription: x\nmetadata:\n  fleet_agentes: [saldos_ferias]\n"
                                "  fleet_ferramentas: [{tipo: sheet_acrescentar, fonte: ferias}]\n---\nx\n", encoding="utf-8")
    agente, passo8 = ciclo.Componente(ciclo.AGENTE, "saldos_ferias"), next(p for p in admissao()["passos"] if p["numero"] == 8)
    assert processos.ferramentas_que_faltam(agente, passo8) == [] and copia_atual(agente)["extra"] == ["antigo"]
    ciclo.Componente(ciclo.SKILL, "antigo").retirar("Pedro", "teste")
    assert [f["tipo"] for f in processos.ferramentas_que_faltam(agente, passo8)] == ["sheet_acrescentar"]
    assert copia_atual(agente)["extra"] == []  # nem volta à cópia de teste


def test_todas_as_skills_do_cartao_levam_etiquetas():
    from fleet.agent_card import build_card_dict
    from fleet.config import AgentConfig

    cfg = AgentConfig.model_validate({"name": "agente_a", "description": "x", "instruction": "x"})
    cartao_ = build_card_dict(cfg, [SimpleNamespace(name="nova", description="y", tags=[], examples=[], skill=SimpleNamespace(instructions="z"))])
    assert [s["tags"] for s in cartao_["skills"]] == [["agente_a"], ["nova"]]


def test_a_sheet_recebe_os_eventos_juntos_e_repete_o_que_o_google_recusar(monkeypatch):
    class Recusa(Exception):
        code = 429

    escritas, falhas = [], [Recusa(), Recusa()]

    class Folha:
        def row_values(self, n):
            return events.HEADER

        def append_rows(self, linhas, value_input_option):
            if falhas:
                raise falhas.pop()
            escritas.append([x[5] for x in linhas])

    monkeypatch.setenv("FLEET_EVENTS_BACKEND", "sheet")
    monkeypatch.setattr(events, "open_worksheet", Folha)
    fila = events.EscritaNaSheet()
    fila.INTERVALO, fila.ESPERAS = 0.05, (0.05, 0.05)
    monkeypatch.setattr(events, "_sheet", fila)
    for i in range(20):
        events.EventLogger(f"agente_{i % 3}").log("ferramenta", str(i), process_id="proc-1")
    fila._executor.shutdown(wait=True)
    assert [x for lote in escritas for x in lote] == [str(i) for i in range(20)]  # nada se perde, e pela ordem
    assert len(escritas) <= 3
