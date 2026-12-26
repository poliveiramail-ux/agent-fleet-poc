"""Perguntas dos agentes a outras pessoas: gravadas com referência, respondidas só por quem foi perguntado e uma só vez."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
import yaml
from google.adk.models import BaseLlm
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from test_criador_ciclo import _call, _text, free_port

from fleet import aprovadores, areas, cache_ficheiros, catalogo, chat, ciclo, espera, gatilhos, mcp_workspace, portal, respostas
from fleet.builder import FleetAgent
from fleet.criador import construir_ferramentas
from fleet.plataforma import Plataforma, _Server, conversar
from fleet.process import CANAL_KEY, LINGUA_KEY, PESSOA_KEY, PROCESS_ID_KEY

ANA, MARTA, PEDRO, RUI = "ana@x.pt", "marta@x.pt", "pedro@x.pt", "rui@x.pt"
AUTORIZAR = {"tipo": "autorizacao", "a_quem": "manager", "pergunta": "Autoriza as férias da Ana de 2 a 6 de agosto?", "o_que_se_sabe": "São 5 dias."}
SALA = {"tipo": "informacao", "a_quem": "manager", "pergunta": "Quem substitui a Ana?"}


@pytest.fixture
def casa(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_HOME", str(tmp_path))
    monkeypatch.setenv("FLEET_EVENTS_BACKEND", "local")
    monkeypatch.setenv("FLEET_EVENTS_FILE", str(tmp_path / "events.csv"))
    monkeypatch.delenv("FLEET_MCP_URL", raising=False)
    linhas = [{"area": a, "aprovador": "Pedro", "email": PEDRO} for a in ("Férias", "Receção de pedidos")]
    monkeypatch.setattr(aprovadores, "areas", lambda: linhas)
    monkeypatch.setattr(aprovadores, "autorizados", lambda area: ["Pedro"])
    monkeypatch.setattr(aprovadores, "emails", lambda area: [PEDRO])
    monkeypatch.setattr(espera, "_pessoas", lambda: {ANA: {MARTA}, MARTA: set(), RUI: {MARTA}})
    emails = []
    monkeypatch.setattr(catalogo, "_send", lambda msg, thread_id=None: emails.append(msg) or {"id": "1"})
    espera.limpar_cache()
    cache_ficheiros.limpar()
    yield SimpleNamespace(emails=emails, pasta=tmp_path)
    espera.limpar_cache()
    cache_ficheiros.limpar()


def perguntar(*perguntas, processo="proc-1", quem=ANA, teste=False, agente="marca_ferias", prazo="5 working days"):
    return espera.pedir("perguntar", process_id=processo, agente=agente, area="Férias", prazo=prazo, quem_pediu=quem, canal="chat",
                        lingua="Portuguese", pedido="Quero férias", perguntas=list(perguntas), teste=teste)


def responder(ref, por=MARTA, decisao="autorizado", resposta="Autorizo"):
    return espera.pedir("responder", referencia=ref, por=por, decisao=decisao, resposta=resposta, por_onde="portal")


# --- guardar ----------------------------------------------------------------------------------
def test_cada_pergunta_tem_a_sua_referencia_e_segue_num_email(casa):
    r = perguntar(AUTORIZAR, SALA)
    assert r["numero"] == "FER-0001" and [x["referencia"] for x in r["perguntas"]] == ["FER-0001-1", "FER-0001-2"]
    assert [(m["To"], m["Subject"][:12]) for m in casa.emails] == [(MARTA, "[FER-0001-1]"), (MARTA, "[FER-0001-2]")]
    corpo = casa.emails[0].get_content()
    assert "São 5 dias." in corpo and "Diga claramente se autoriza" in corpo and "Diga claramente" not in casa.emails[1].get_content()
    assert all(x["lembrete"] < x["limite"] for x in r["perguntas"])
    # O mesmo agente, outra vez, para o mesmo pedido: não repete a pergunta à pessoa.
    assert perguntar(AUTORIZAR)["repetido"] and len(casa.emails) == 2
    # Outro agente no mesmo pedido continua a numeração; outro pedido tem outro número.
    assert perguntar(SALA, agente="outro")["perguntas"][0]["referencia"] == "FER-0001-3"
    assert perguntar(SALA, processo="proc-2")["numero"] == "FER-0002"


def test_um_teste_fica_marcado_e_nao_envia_emails(casa):
    assert perguntar(AUTORIZAR, teste=True)["perguntas"][0]["teste"] == "sim" and not casa.emails


def test_se_o_email_falha_a_pergunta_fica_gravada_e_o_portal_avisa(casa, monkeypatch):
    def falha(msg, thread_id=None):
        raise RuntimeError("token expirado")

    monkeypatch.setattr(catalogo, "_send", falha)
    perguntar(AUTORIZAR)
    assert espera.para_portal()[0]["email_enviado"] == "not sent: RuntimeError"


@pytest.mark.parametrize(("pergunta", "quem", "porque"), [
    ({**AUTORIZAR, "a_quem": ANA}, ANA, "own request"),
    ({**AUTORIZAR, "a_quem": RUI}, ANA, "can't authorise"),
    ({**SALA, "a_quem": "alguem@fora.com"}, ANA, "not in the staff data"),
    ({**SALA, "a_quem": "Marta"}, ANA, "not a work email"),
    (SALA, "Ana", "doesn't say who is asking"),
])
def test_so_se_pergunta_a_quem_pode_responder(casa, pergunta, quem, porque):
    with pytest.raises(espera.NaoPode, match=porque):
        perguntar(pergunta, quem=quem)
    assert not casa.emails and espera.para_portal() == []


def test_sem_responsavel_pergunta_ao_aprovador_da_area(casa):
    assert perguntar(AUTORIZAR, quem=MARTA)["perguntas"][0]["a_quem"] == PEDRO
    with pytest.raises(espera.NaoPode, match="nobody to ask"):
        perguntar(AUTORIZAR, quem=PEDRO, processo="proc-2")  # o aprovador não autoriza o seu próprio pedido


# --- responder ----------------------------------------------------------------------------------
def test_so_responde_quem_foi_perguntado_e_uma_vez(casa):
    perguntar(AUTORIZAR, SALA)
    with pytest.raises(espera.NaoPode, match="another person"):
        responder("FER-0001-1", por=RUI)
    with pytest.raises(espera.NaoPode, match="clear yes or no"):
        responder("FER-0001-1", decisao="")
    with pytest.raises(espera.NaoPode, match="There is no question"):
        responder("FER-0009-1")
    assert responder("fer-0001-1", por=f"Marta <{MARTA.upper()}>")["decisao"] == "autorizado"
    with pytest.raises(espera.NaoPode, match=r"already answered \(autorizado\)"):
        responder("FER-0001-1", decisao="recusado")
    with pytest.raises(espera.NaoPode, match="empty"):
        responder("FER-0001-2", decisao="", resposta=" ")
    r = espera.pedir("de", email=MARTA, referencias=["FER-0001-1", "FER-0009-1"])
    assert [x["referencia"] for x in r["abertas"]] == ["FER-0001-2"]
    assert "already answered" in r["citadas"]["FER-0001-1"] and "not a question" in r["citadas"]["FER-0009-1"]


def test_se_a_folha_falha_nada_se_altera_e_o_portal_avisa(casa, monkeypatch):
    from fastapi.testclient import TestClient

    perguntar(AUTORIZAR)
    api = TestClient(portal.create_app(SimpleNamespace(registry_url="", instancias={}, erros={})))
    with monkeypatch.context() as m:
        m.setattr(espera, "_abrir", lambda: 1 / 0)
        espera.limpar_cache()
        assert api.get("/api/perguntas").status_code == 502
        r = api.post("/api/perguntas/FER-0001-1", json={"por": MARTA, "decisao": "autorizado"})
        assert r.status_code == 502 and "not recorded" in r.json()["detail"]
    [x] = api.get("/api/perguntas").json()["perguntas"]
    assert x["estado"] == "à espera" and x["quem_pediu"] == ANA
    assert [q["referencia"] for q in api.get("/api/chat/perguntas", params={"pessoa": MARTA}).json()["perguntas"]] == ["FER-0001-1"]
    assert api.get("/api/chat/perguntas", params={"pessoa": RUI}).json() == {"perguntas": []}
    assert api.post("/api/perguntas/FER-0001-1", json={"por": RUI, "decisao": "autorizado"}).status_code == 409
    assert api.post("/api/perguntas/FER-0001-1", json={"por": MARTA, "decisao": "autorizado"}).json()["por_onde"] == "portal"


async def test_pelo_servidor_mcp(casa, monkeypatch):
    """Com o servidor MCP, é ele que escreve: os outros pedem-lho por HTTP e recebem a mesma recusa."""
    porta = free_port()
    server = _Server(uvicorn.Config(mcp_workspace.app(), host="127.0.0.1", port=porta, log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    try:
        feitas = []
        orig = espera.executar
        # O servidor corre neste processo: tira-se o endereço antes de executar, como no contentor dele.
        monkeypatch.setattr(espera, "executar", lambda op, dados: feitas.append(op) or orig(op, dados))
        monkeypatch.setenv("FLEET_MCP_URL", f"http://127.0.0.1:{porta}/mcp")
        r = await asyncio.to_thread(perguntar, AUTORIZAR)
        assert r["numero"] == "FER-0001" and feitas == ["perguntar"]
        with pytest.raises(espera.NaoPode, match="another person"):
            await asyncio.to_thread(responder, "FER-0001-1", RUI)
        monkeypatch.setattr(espera, "_abrir", lambda: 1 / 0)
        with pytest.raises(espera.Indisponivel):
            await asyncio.to_thread(responder, "FER-0001-1")
    finally:
        server.should_exit = True
        await task
    with pytest.raises(espera.Indisponivel, match="can't be reached"):
        await asyncio.to_thread(responder, "FER-0001-1")


def test_a_folha_google_guarda_o_texto_como_texto(monkeypatch):
    """Colunas por outra ordem e uma a mais; um texto que parece uma fórmula não é uma."""
    cab = ["Minha nota", *reversed(espera.COLUNAS[espera.PEDIDOS].values())]
    dados, opcoes = [cab], []

    class Ws:
        def get_all_values(self):
            return [list(x) for x in dados]

        def append_rows(self, linhas, value_input_option):
            opcoes.append(value_input_option)
            dados.extend(linhas)

        def batch_update(self, xs, value_input_option):
            opcoes.append(value_input_option)
            for x in xs:
                import gspread

                r, c = gspread.utils.a1_to_rowcol(x["range"])
                dados[r - 1][c - 1] = x["values"][0][0]

    f = espera._Sheet.__new__(espera._Sheet)
    f.sh = SimpleNamespace(worksheet=lambda n: Ws())
    f.juntar(espera.PEDIDOS, [{"numero": "FER-0001", "pedido": "=1+1"}])
    f.mudar(espera.PEDIDOS, "numero", "FER-0001", {"estado": "à espera"})
    [x] = f.ler(espera.PEDIDOS)
    assert (x["numero"], x["pedido"], x["estado"], x["area"]) == ("FER-0001", "=1+1", "à espera", "") and set(opcoes) == {"RAW"}
    cab.remove("Pedido")
    with pytest.raises(ValueError, match="no column Pedido"):
        f.ler(espera.PEDIDOS)


# --- o agente que pergunta --------------------------------------------------------------------------
class Pergunta(BaseLlm):
    model: str = "pergunta"
    mensagem: str = "Pedi a autorização. O pedido [number] espera até [deadline]."

    async def generate_content_async(self, llm_request, stream=False):
        feitas = [p.function_response for p in llm_request.contents[-1].parts if p.function_response]
        yield _text(str(feitas[0].response)) if feitas else _call(
            catalogo.PERGUNTAR, {"perguntas": [AUTORIZAR], "pedido": "Quero férias", "mensagem": self.mensagem})


async def _agente(casa, modelo, meta, stage="producao"):
    d = casa.pasta / "agents" / "marca_ferias"
    d.mkdir(parents=True, exist_ok=True)
    (d / "agent.yaml").write_text(yaml.safe_dump({
        "name": "marca_ferias", "description": "Marca", "instruction": "Marca.", "area": "Férias", "can_call_agents": False,
        "prazo_resposta": "2 working days", "ferramentas": [{"tipo": "perguntar_esperar"}]}, allow_unicode=True), encoding="utf-8")
    fa = FleetAgent(d, model=modelo, stage=stage)
    return await conversar(Runner(app_name="t", agent=fa.agent, session_service=InMemorySessionService()), "Quero férias", "s", "a2a", meta)


async def test_o_agente_pergunta_termina_e_diz_o_numero_e_o_prazo(casa):
    meta = {PESSOA_KEY: f"Ana <{ANA}>", PROCESS_ID_KEY: "proc-9", LINGUA_KEY: "Portuguese", CANAL_KEY: "chat"}
    r = await _agente(casa, Pergunta(), meta)
    [x] = espera.para_portal()
    assert r["resposta"] == f"Pedi a autorização. O pedido FER-0001 espera até {espera.por_extenso(x['limite'], 'Portuguese')}."
    assert (x["a_quem"], x["quem_pediu"], x["process_id"], x["agente"]) == (MARTA, ANA, "proc-9", "marca_ferias") and len(casa.emails) == 1
    # Sem saber a língua (um teste no portal), vale a do pedido: a data não sai em inglês.
    sem = {k: v for k, v in meta.items() if k != LINGUA_KEY}
    r = await _agente(casa, Pergunta(mensagem="O seu pedido é o [number] e espera até ao dia [deadline]."), {**sem, PROCESS_ID_KEY: "p0"}, stage="teste")
    assert espera.por_extenso(x["limite"], "Portuguese") in r["resposta"]
    # Sem o número e o prazo, nada se pergunta; em teste não se envia nada.
    assert "Nothing was asked" in (await _agente(casa, Pergunta(mensagem="Já pedi."), {**meta, PROCESS_ID_KEY: "p2"}))["resposta"]
    await _agente(casa, Pergunta(), {**meta, PROCESS_ID_KEY: "p3"}, stage="teste")
    assert len(casa.emails) == 1 and [x["teste"] for x in espera.para_portal()] == ["", "sim", "sim"]


async def test_o_criador_grava_o_prazo_e_recusa_um_que_nao_se_le(casa):
    guardar = {f.__name__: f for f in construir_ferramentas(None)}["guardar_agente"]
    args = ("marca_ferias", "Marca férias", "Marca férias.", ["marcar férias"], [{"tipo": "perguntar_esperar"}],
            [{"pergunta": "Quero férias", "esperado": "Pergunta ao responsável"}], "Férias", "Pedro", ["Quero férias", "Marca-me férias"])
    assert any("prazo_resposta" in e for e in (await guardar(*args, prazo_resposta="uns dias", simular=True))["erros"])
    await guardar(*args, prazo_resposta="3 working days")
    assert ciclo.Componente(ciclo.AGENTE, "marca_ferias").definicao()["prazo_resposta"] == "3 working days"
    await guardar(*args, alterar_existente=True)
    assert ciclo.Componente(ciclo.AGENTE, "marca_ferias").definicao()["prazo_resposta"] == "3 working days"  # fica o que tinha


# --- a receção que grava ------------------------------------------------------------------------------
def contexto(texto, pessoa=MARTA, estado=None):
    ctx = SimpleNamespace(state=estado if estado is not None else {}, invocation_id="i", agent_name="r",
                          run_config=SimpleNamespace(custom_metadata={"a2a_metadata": {PESSOA_KEY: pessoa, CANAL_KEY: "chat"}}))
    respostas.comecar(ctx, texto)
    return ctx


async def gravar(ctx, ref, decisao, palavras):
    g = respostas.ferramenta(False, SimpleNamespace(log=lambda *a, **k: None))
    return await g(ref, decisao, palavras, "Gravado.", ctx)


async def test_a_plataforma_confirma_a_referencia_as_palavras_e_a_condicao(casa):
    perguntar(AUTORIZAR, SALA)
    ctx = contexto("Autorizo as férias da Ana.")
    assert "FER-0001-1" in await respostas.do_pedido(ctx, False)
    assert "didn't say" in (await gravar(ctx, "FER-0001-1", "yes", "Autorizo"))["error"]
    # Depois de a ver escrita na resposta, um "sim, essa" já chega.
    respostas.mostrar(ctx, "É a FER-0001-1?")
    ctx = contexto("Sim, autorizo", estado=ctx.state)
    assert "copied exactly" in (await gravar(ctx, "FER-0001-1", "yes", "Autorizo tudo"))["error"]
    assert (await gravar(ctx, "FER-0001-1", "yes", "Sim, autorizo"))["status"] == "ok"
    ctx = contexto("FER-0001-2: o Rui, se puder")
    assert (await gravar(ctx, "FER-0001-2", "", "o Rui, se puder"))["status"] == "ok"  # só uma autorização não leva condições
    assert [x["por_onde"] for x in espera.para_portal()] == ["chat", "chat"]

    perguntar(AUTORIZAR, processo="proc-2")
    for sim in ("Autorizo se for na semana seguinte", "Yes, but only 3 days"):
        ctx = contexto(f"FER-0002-1: {sim}")
        assert "condition" in (await gravar(ctx, "FER-0002-1", "yes", sim))["error"]
    ctx = contexto("FER-0002-1: autorizo", pessoa=RUI)
    assert "is not a question" in await respostas.do_pedido(ctx, False)
    assert "another person" in (await gravar(ctx, "FER-0002-1", "yes", "autorizo"))["error"]


async def test_a_referencia_do_texto_citado_num_email_nao_conta(casa):
    perguntar(AUTORIZAR, SALA)
    ctx = contexto("Subject: Re: férias\n\nAutorizo.\n\nEm 3 de agosto, o RH escreveu:\n> Referência: FER-0001-1")
    assert "error" in await gravar(ctx, "FER-0001-1", "yes", "Autorizo.")
    ctx = contexto("Subject: Re: [FER-0001-1] Autoriza?\n\nAutorizo.\n\n> texto")
    assert (await gravar(ctx, "FER-0001-1", "yes", "Autorizo."))["status"] == "ok"


async def test_a_rececao_em_teste_nunca_grava_na_folha(casa):
    perguntar(AUTORIZAR)
    em_teste = respostas.ferramenta(True, SimpleNamespace(log=lambda *a, **k: None))
    for pessoa, esperado in ((RUI, "error"), (MARTA, "simulado")):
        r = await em_teste("FER-0001-1", "yes", "autorizo", "Gravado.", contexto("FER-0001-1: autorizo", pessoa=pessoa))
        assert r["status"] == esperado
    assert espera.para_portal()[0]["estado"] == "à espera"


async def test_uma_pergunta_de_teste_nao_aparece_a_quem_trabalha(casa):
    perguntar(AUTORIZAR, teste=True)
    assert "No question is waiting" in await respostas.do_pedido(contexto("Olá"), False)


# --- tudo ligado: receções do chat e do email, por A2A ----------------------------------------------------
class RececaoDoChat(BaseLlm):
    """Grava a resposta, se a mensagem tem uma referência, e passa o resto à primeira área."""

    model: str = "rececao"

    async def generate_content_async(self, llm_request, stream=False):
        texto = next(p.text for c in reversed(llm_request.contents) if c.role == "user" for p in c.parts if p.text)
        ditas = [p.function_response.name for p in llm_request.contents[-1].parts if p.function_response]
        ref = espera.REFERENCIA.search(texto)
        areas_ = next((t for t in llm_request.tools_dict if t in ("areas_disponiveis", "areas_da_organizacao")), "")
        if ref and not ditas:
            assert ref[0] in str(llm_request.config.system_instruction)  # a plataforma mostrou-lhe a pergunta
            yield _call("gravar_resposta", {"referencia": ref[0], "decisao": "yes", "palavras": "Autorizo.", "confirmacao": f"Gravei a {ref[0]}."})
        elif "saldo" in texto and (not ditas or ditas == ["gravar_resposta"]):
            yield _call(areas_, {})
        elif ditas == ["areas_disponiveis"]:
            yield _call("perguntar_area", {"area": "Férias", "pedido": "Qual é o meu saldo?"})
        else:
            yield _text(f"Gravei a {ref[0]}." if ref else "Olá.")


class Responde(BaseLlm):
    model: str = "responde"

    async def generate_content_async(self, llm_request, stream=False):
        ditas = [p.function_response for p in llm_request.contents[-1].parts if p.function_response]
        if "especialistas_da_area" not in llm_request.tools_dict:
            yield _text("Tem 4 dias.")
        elif not ditas:
            yield _call("especialistas_da_area", {})
        elif ditas[0].name == "especialistas_da_area":
            yield _call("call_agent", {"agent_name": ditas[0].response["especialistas"][0]["nome"], "message": "saldo?"})
        else:
            yield _text("Tem 4 dias.")


async def test_a_rececao_aprovada_atende_o_chat_e_as_duas_gravam(casa, monkeypatch):
    (casa.pasta / "fontes.yaml").write_text(yaml.safe_dump({"fontes": {"caixa_rh": {
        "tipo": "gmail", "descricao": "Caixa do RH", "area_rececao": "Receção de pedidos"}}}), encoding="utf-8")
    d = {"name": "saldos", "description": "Saldo de férias", "area": "Férias", "capabilities": ["saldo"],
         "testes": [{"pergunta": "Saldo?", "esperado": "x"}]}
    c = ciclo.Componente(ciclo.AGENTE, "saldos")
    c.dir.mkdir(parents=True)
    c.ficheiro.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
    cache_ficheiros.limpar()
    c.registar("guardado", por="Pedro")
    c.publicar("Pedro")
    areas.criar_principal("Férias", "Pedro", c).publicar("Pedro")
    assert {m.split(":")[0] for m in areas.manter()} == {"rececao_caixa_rh", "rececao_chat"}
    for nome in ("rececao_caixa_rh", "rececao_chat"):
        ciclo.Componente(ciclo.AGENTE, nome).publicar("Pedro")
    enviados = []
    monkeypatch.setattr(catalogo, "responder_no_gmail", lambda id_, texto, simular=False: enviados.append(texto) or {
        "status": "ok", "para": MARTA, "assunto": "Re"})
    plat = Plataforma(host="127.0.0.1", registry_port=free_port(), portal_port=free_port(), base_port=free_port(),
                      model_factory=lambda nome, stage: RececaoDoChat() if nome.startswith("rececao_") else Responde())
    await plat.iniciar(gatilhos=False)
    try:
        perguntar(AUTORIZAR)
        perguntar(AUTORIZAR, processo="proc-2")
        # A peça interna já não atende ninguém.
        monkeypatch.setattr(chat.Chat, "pedido", lambda *a: 1 / 0)
        async with httpx.AsyncClient(base_url=plat.portal_url, timeout=30) as api:
            marta = {"pessoa": MARTA, "nome": "Marta"}
            r = (await api.post("/api/chat/mensagem", json={**marta, "texto": "FER-0001-1: Autorizo. E qual é o meu saldo?"})).json()
            assert r["mensagem"]["texto"] == "Gravei a FER-0001-1.\n\nTem 4 dias." and r["mensagem"]["areas"] == ["Férias"]
            r = (await api.post("/api/chat/mensagem", json={**marta, "texto": "Olá", "conversa": r["conversa"]["id"]})).json()
            assert r["mensagem"]["texto"] == "Olá."
            conversa = (await api.get(f"/api/chat/conversas/{r['conversa']['id']}", params=marta)).json()
            assert len(conversa["mensagens"]) == 4 and "a2a" not in conversa
            # Sem resposta de nenhum agente: um aviso, e nada fica na conversa como se fosse uma resposta.
            async def falha(*a, **k):
                raise RuntimeError("em baixo")

            with monkeypatch.context() as m:
                m.setattr(chat, "enviar", falha)
                f = await api.post("/api/chat/mensagem", json={**marta, "texto": "Olá", "conversa": r["conversa"]["id"]})
            assert f.status_code == 502 and "No agent answered" in f.json()["detail"]
        out = await gatilhos.entregar(plat, "rececao_caixa_rh", {
            "email_id": "m1", "de": f"Marta <{MARTA}>", "assunto": "Re: [FER-0002-1] Autoriza?", "data": "", "texto": "Autorizo."})
        assert out["envio"]["status"] == "ok" and enviados == ["Gravei a FER-0002-1."]
        assert {x["referencia"]: (x["decisao"], x["por_onde"]) for x in espera.para_portal()} == {
            "FER-0001-1": ("autorizado", "chat"), "FER-0002-1": ("autorizado", "email inbox")}
    finally:
        await plat.parar()


# --- o que a receção diz tem de ser verdade ---------------------------------------------------------------
class DizQueRegistou(BaseLlm):
    model: str = "diz"
    frase: str

    async def generate_content_async(self, llm_request, stream=False):
        ditas = [p.function_response for p in llm_request.contents[-1].parts if p.function_response]
        yield _text(f"Registado: {ditas[0].response['status']}. No area handles this." if ditas else self.frase)


@pytest.mark.parametrize("qual", ["chat", "email"])
async def test_se_diz_que_registou_fica_mesmo_registado(casa, monkeypatch, qual):
    async def nada(*a):
        return []

    monkeypatch.setattr(chat, "areas_em_producao", nada)
    from fleet.fontes import Fonte
    comp = areas.criar_rececao(areas._rececao_do_chat("Receção", None) if qual == "chat"
                               else areas._rececao_da_caixa(Fonte("rh", "gmail", "Caixa do RH", area_rececao="Receção"), None))

    async def pedir(frase, texto="Que restaurantes há perto?"):
        fa = FleetAgent(comp.dir, model=DizQueRegistou(frase=frase), stage="teste")
        return await conversar(Runner(app_name="t", agent=fa.agent, session_service=InMemorySessionService()), texto, "s", "a2a", {PESSOA_KEY: MARTA})

    for frase in ("No area handles this. I've logged your request so it's on record.", "Nenhuma das áreas trata disso.", "O seu pedido ficou registado."):
        r = await pedir(frase)
        assert [f["nome"] for f in r["ferramentas"]] == ["registar_sem_dono"] and r["resposta"].startswith("Registado: simulado")
        assert r["ferramentas"][0]["args"]["pedido"] == "Que restaurantes há perto?"
    for frase in ("Posso ajudar com férias e dúvidas de lei.", "A resposta à TES-0000-1 ficou registada.", "Your answer was recorded."):
        assert (await pedir(frase))["ferramentas"] == []
    # Uma referência mal copiada é acertada pela que a pessoa escreveu; as que ela tem à espera ficam como estão.
    r = await pedir("A FER-0009999-1 não existe. Tem à espera a TES-0000-1.", "FER-9999-1: autorizo.")
    assert r["resposta"] == "A FER-9999-1 não existe. Tem à espera a TES-0000-1."
