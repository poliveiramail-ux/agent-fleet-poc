"""As pessoas são reconhecidas pelo email, nunca pelo nome."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from fleet import catalogo, identidade
from fleet.process import PESSOA_KEY

from test_criador_ciclo import home  # noqa: F401

SALDOS = [
    {"Nome": "Ana Silva", "Email": "ana.m.silva@empresa.pt", "Dias": 15},
    {"Nome": "Ana Silva", "Email": "ana.silva@empresa.pt", "Dias": 7},
]


class Folha:
    def __init__(self, linhas):
        self.linhas, self.novas, self.mudadas = linhas, [], []

    def row_values(self, i):
        return list(self.linhas[0])

    def get_all_records(self):
        return [dict(r) for r in self.linhas]

    def append_row(self, row, value_input_option=None):
        self.novas.append(row)

    def update_cell(self, *a):
        self.mudadas.append(a)


@pytest.fixture
def ferramentas(home, monkeypatch):  # noqa: F811
    def abrir(linhas):
        folha = Folha(linhas)
        monkeypatch.setattr(catalogo, "_worksheet", lambda sheet_id, separador: folha)
        fns = catalogo.construir([{"tipo": t, "fonte": "ferias"} for t in ("sheet_ler", "sheet_acrescentar", "sheet_atualizar")],
                                 catalogo.Contexto("agente"))
        return folha, *fns

    return abrir


def pedido(**estado):
    return SimpleNamespace(state=estado, agent_name="agente", invocation_id="i", run_config=None)


CTX = pedido(simular="1")  # um teste que não diz quem pede: sem o limite de quem pode ver (test_acesso.py)


def test_o_saldo_de_alguem_com_o_mesmo_nome_nunca_aparece(ferramentas):
    _, ler, *_ = ferramentas(SALDOS)
    r = ler("Saldos", CTX, "Nome", "Ana Silva")
    assert r["status"] == "erro" and "'Email'" in r["erro"]
    for escrito in ("ana.silva@empresa.pt", "Ana Silva <Ana.Silva@empresa.pt>"):
        assert ler("Saldos", CTX, "Email", escrito)["linhas"] == [SALDOS[1]]
    assert ler("Saldos", CTX, "Email", "ana@empresa.pt")["linhas"] == []
    # Sem filtrar por email vêm as linhas, mas sem nomes por onde escolher a errada.
    for r in (ler("Saldos", CTX), ler("Saldos", CTX, "Dias", "7")):
        assert r["linhas"] and all("Nome" not in x and x["Email"] for x in r["linhas"])


def test_nao_se_escreve_na_linha_de_ninguem_pelo_nome(ferramentas):
    folha, _, acrescentar, atualizar = ferramentas(SALDOS)
    assert atualizar("Saldos", "Nome", "Ana Silva", {"Dias": 0}, CTX)["status"] == "erro"
    assert acrescentar("Saldos", {"Nome": "Ana Silva", "Dias": 3}, CTX)["status"] == "erro"
    assert not folha.novas and not folha.mudadas
    assert atualizar("Saldos", "Email", "ana.silva@empresa.pt", {"Dias": 6}, CTX)["status"] == "ok"
    assert folha.mudadas == [(3, 3, 6)]
    assert acrescentar("Saldos", {"Nome": "Ana Silva", "Email": "ana.silva@empresa.pt", "Dias": 3}, CTX)["status"] == "ok"


def test_so_conta_o_nome_de_uma_pessoa(ferramentas):
    # Sem coluna de email, "Nome" pode ser o de um feriado; "Colaborador" só pode ser uma pessoa.
    _, ler, *_ = ferramentas([{"Nome": "Natal", "Data": "2026-12-25"}])
    assert ler("Feriados", CTX, "Nome", "natal")["total"] == 1
    _, ler, *_ = ferramentas([{"Colaborador": "Ana Silva", "Dias": 7}])
    assert "no email column" in ler("Saldos", CTX, "Colaborador", "Ana Silva")["erro"]
    # Uma coluna "Colaborador" com emails é uma identificação válida.
    _, ler, *_ = ferramentas([{"Colaborador": "ana@empresa.pt", "Dias": 7}])
    assert ler("Saldos", CTX, "Colaborador", "ana@empresa.pt")["total"] == 1
    assert identidade.colunas_de_nome(["ID", "Nº colaborador", "Nome do curso", "E-mail", "Nome do colaborador", "Name"]) == [
        "Nome do colaborador", "Name"]


def test_a_rececao_so_aceita_um_email():
    from fleet.chat import chave_pessoa

    assert chave_pessoa(" Ana.Silva@Empresa.pt ") == "ana.silva@empresa.pt"
    for nome in ("Ana Silva", "", "ana@"):
        with pytest.raises(ValueError):
            chave_pessoa(nome)


async def test_cada_agente_recebe_da_plataforma_o_email_de_quem_pede(home, tmp_path):  # noqa: F811
    from fleet.builder import FleetAgent
    from test_criador_ciclo import AgenteFalso

    d = tmp_path / "saldos"
    d.mkdir()
    (d / "agent.yaml").write_text("name: saldos\ndescription: Saldos\ninstruction: Diz o saldo.\n", encoding="utf-8")
    agente = FleetAgent(d, model=AgenteFalso())
    assert "NEVER by their name" in agente.agent.instruction

    async def instrucoes(pessoa):
        juntas: list[str] = []
        config = SimpleNamespace(custom_metadata={"a2a_metadata": {PESSOA_KEY: pessoa}})
        await agente.agent.before_model_callback(SimpleNamespace(run_config=config, state={}, invocation_id="i"), SimpleNamespace(append_instructions=juntas.extend, contents=[]))
        return " ".join(juntas)

    assert "ana.silva@empresa.pt" in await instrucoes("Ana Silva <ana.silva@empresa.pt>")
    assert "Ana Silva" not in await instrucoes("Ana Silva <ana.silva@empresa.pt>") and await instrucoes("Ana Silva") == ""


def test_a_resposta_vai_a_quem_foi_reconhecido_e_nao_ao_reply_to(monkeypatch):
    cabecalhos = [{"name": "From", "value": "Ana <ana@empresa.pt>"}, {"name": "Reply-To", "value": "outra@fora.pt"},
                  {"name": "Subject", "value": "Saldo"}]
    enviados = []
    feito = lambda r: SimpleNamespace(execute=lambda: r)  # noqa: E731
    api = SimpleNamespace(get=lambda **k: feito({"id": "1", "threadId": "t", "payload": {"headers": cabecalhos}}))
    monkeypatch.setattr(catalogo, "_gmail", lambda: SimpleNamespace(users=lambda: SimpleNamespace(messages=lambda: api)))
    monkeypatch.setattr(catalogo, "_send", lambda msg, thread_id=None: enviados.append(msg["To"]))
    monkeypatch.setattr(catalogo, "marcar_lido", lambda email_id: None)
    assert catalogo.responder_no_gmail("1", "Tem 12 dias.")["para"] == "Ana <ana@empresa.pt>"
    assert enviados == ["Ana <ana@empresa.pt>"]


async def test_uma_pergunta_de_teste_diz_quem_a_faz(home, tmp_path):  # noqa: F811
    """O email da pergunta segue como num pedido real, e o principal da área herda-o."""
    import httpx
    import yaml

    from fleet import areas, ciclo
    from fleet.portal import create_app

    comp = ciclo.Componente(ciclo.AGENTE, "saldos")
    comp.dir.mkdir(parents=True)
    comp.ficheiro.write_text(yaml.safe_dump({
        "name": "saldos", "description": "Saldos", "area": "Férias", "testes": [
            {"pergunta": "Que saldo tenho?", "esperado": "4", "email": "Ana@Empresa.pt"},
            {"pergunta": "Quem és?", "esperado": "", "email": ""}]}), encoding="utf-8")
    assert [t.get("email") for t in areas.testes_do_principal(comp)] == ["ana@empresa.pt", None]
    pedidos = []

    async def perguntar(nome, stage, texto, sessao, user_id="", meta=None):
        pedidos.append(meta)
        return {"resposta": "4", "ferramentas": []}

    plataforma = SimpleNamespace(registry_url="", instancias={("saldos", "teste"): SimpleNamespace(url="")}, erros={}, perguntar=perguntar)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(plataforma)), base_url="http://t") as c:
        r = await c.post("/api/testes/agente/saldos/correr", json={})
    assert r.status_code == 200 and pedidos == [{PESSOA_KEY: "ana@empresa.pt"}, None]
