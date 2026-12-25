"""Um agente só mostra a cada pessoa os dados dela; os da equipa, ao responsável, só se o agente o declarar."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from google.adk.models.base_llm import BaseLlm

from fleet import acesso, catalogo
from fleet.process import PESSOA_KEY

from test_criador_ciclo import _call, _text, free_port, home  # noqa: F401
from test_identidade import Folha, pedido

ANA, RUI, MARTA = "ana@empresa.pt", "rui@empresa.pt", "marta@empresa.pt"
SEPARADORES = {
    "Saldos": [{"email": ANA, "saldo": 4}, {"email": RUI, "saldo": 9}, {"email": MARTA, "saldo": 1}],
    "Colaboradores": [{"email": ANA, "nome": "Ana", "responsavel_email": f"Marta <{MARTA}>"},
                      {"email": RUI, "nome": "Rui", "responsavel_email": "outra@empresa.pt"},
                      {"email": MARTA, "nome": "Marta", "responsavel_email": ""}],
    "Pedidos": [{"id": 1, "email": ANA, "estado": "Pendente"}, {"id": 2, "email": RUI, "estado": "Pendente"}],
    "Feriados": [{"Data": "2026-12-25", "Feriado": "Natal"}],
    "Avaliações": [{"Colaborador": "Ana", "nota": 5}],
}


@pytest.fixture
def folha(home, monkeypatch):  # noqa: F811
    folhas = {n: Folha(linhas) for n, linhas in SEPARADORES.items()}
    monkeypatch.setattr(catalogo, "_worksheet", lambda sheet_id, separador: folhas[separador])
    monkeypatch.setattr(catalogo, "_spreadsheet", lambda sheet_id: SimpleNamespace(worksheets=lambda: list(folhas.values())))
    monkeypatch.setattr(catalogo, "_responsaveis_cache", {})

    def abrir(stage=catalogo.STAGE_PRODUCAO, equipa=False):
        fns = catalogo.construir([{"tipo": t, "fonte": "ferias"} for t in ("sheet_ler", "sheet_acrescentar", "sheet_atualizar")],
                                 catalogo.Contexto("agente", stage, equipa))
        return SimpleNamespace(ler=fns[0], acrescentar=fns[1], atualizar=fns[2], folhas=folhas)

    return abrir


def vistos(r):
    return [x["email"] for x in r["linhas"]]


def test_por_omissao_cada_um_so_ve_o_seu(folha):
    f = folha()
    ana, marta = (pedido(pessoa=p) for p in (f"Ana <{ANA.upper()}>", MARTA))
    assert vistos(f.ler("Saldos", ana, "email", ANA)) == [ANA]
    # Nem o responsável vê os da equipa, seja qual for a forma de os pedir.
    recusa = f.ler("Saldos", marta, "email", ANA)
    assert recusa["status"] == "erro" and "not even to their manager" in recusa["erro"]
    assert recusa == f.ler("Saldos", marta, "email", "ninguem@empresa.pt")  # nem fica a saber se há dados
    r = f.ler("Saldos", marta)
    assert vistos(r) == [MARTA] and r["total"] == 1 and r["aviso"]
    r = f.ler("Saldos", ana, "saldo", "9")
    assert r["linhas"] == [] and r["total"] == 0 and r["aviso"]
    assert vistos(f.ler("Colaboradores", marta, "responsavel_email", MARTA)) == []


def test_com_a_excecao_declarada_o_responsavel_ve_a_equipa_direta(folha):
    f = folha(equipa=True)
    ana, marta, rui = (pedido(pessoa=p) for p in (ANA, MARTA, RUI))
    assert vistos(f.ler("Saldos", marta, "email", ANA)) == [ANA]
    assert vistos(f.ler("Saldos", marta)) == [ANA, MARTA]
    assert f.ler("Saldos", marta, "email", RUI)["status"] == "erro"  # não é da equipa dela
    assert f.ler("Saldos", ana, "email", RUI)["status"] == f.ler("Saldos", rui, "email", ANA)["status"] == "erro"
    # Só a dependência direta: a chefe da Marta não vê a Ana.
    f.folhas["Colaboradores"].linhas = [{**x, "responsavel_email": RUI} if x["email"] == MARTA else x for x in SEPARADORES["Colaboradores"]]
    catalogo._responsaveis_cache.clear()
    assert vistos(f.ler("Saldos", rui)) == [RUI, MARTA]


def test_um_separador_sem_pessoas_e_para_todos_e_um_sem_email_para_ninguem(folha):
    f = folha()
    r = f.ler("Feriados", pedido(pessoa=ANA))
    assert r["total"] == 1 and "aviso" not in r
    assert f.ler("Avaliações", pedido(pessoa=ANA))["linhas"] == []


def test_sem_se_saber_quem_pede_so_um_teste_ve(folha):
    assert folha().ler("Saldos", pedido())["status"] == "erro"
    assert folha().ler("Feriados", pedido())["status"] == "ok"
    assert folha("teste").ler("Saldos", pedido())["total"] == 3
    assert folha().ler("Saldos", pedido(simular="1"))["total"] == 3
    assert vistos(folha("teste").ler("Saldos", pedido(pessoa=ANA))) == [ANA]


def test_um_passo_de_um_processo_le_com_a_mesma_regra_mas_pode_escrever(folha):
    f, passo = folha(), pedido(pessoa=ANA, passo="2")
    assert vistos(f.ler("Saldos", passo)) == [ANA]
    assert f.ler("Saldos", passo, "email", RUI)["status"] == f.ler("Saldos", pedido(passo="2"))["status"] == "erro"
    assert vistos(folha(equipa=True).ler("Saldos", pedido(pessoa=MARTA, consulta="1"))) == [ANA, MARTA]
    # A admissão de alguém: a linha é de outra pessoa, e o passo foi aprovado pela área.
    assert f.acrescentar("Colaboradores", {"email": "novo@empresa.pt", "nome": "Novo", "responsavel_email": MARTA}, passo)["status"] == "ok"
    assert f.atualizar("Pedidos", "id", "2", {"estado": "Aprovado"}, passo)["status"] == "ok"


def test_nao_se_muda_nem_se_escreve_sobre_quem_nao_se_ve(folha):
    f = folha()
    ana, marta = pedido(pessoa=ANA), pedido(pessoa=MARTA)
    assert f.atualizar("Pedidos", "id", "2", {"estado": "Cancelado"}, ana)["status"] == "erro"
    assert f.atualizar("Pedidos", "id", "2", {"email": ANA}, ana)["status"] == "erro"
    assert f.atualizar("Pedidos", "id", "1", {"email": RUI}, ana)["status"] == "erro"
    assert f.atualizar("Pedidos", "id", "1", {"estado": "Aprovado"}, marta)["status"] == "erro"
    assert f.atualizar("Pedidos", "email", RUI, {"estado": "x"}, ana) == f.atualizar("Pedidos", "email", "ninguem@empresa.pt", {"estado": "x"}, ana)
    assert f.acrescentar("Pedidos", {"id": 3, "email": RUI, "estado": "Pendente"}, ana)["status"] == "erro"
    # Ninguém se põe como responsável de um colega para lhe ver os dados, nem sem dizer de quem é a linha.
    for quem in ({"email": RUI}, {}):
        assert f.acrescentar("Colaboradores", {**quem, "responsavel_email": ANA}, ana)["status"] == "erro"
    assert not any(x.mudadas or x.novas for x in f.folhas.values())
    assert f.acrescentar("Pedidos", {"id": 3, "email": ANA, "estado": "Pendente"}, ana)["status"] == "ok"
    e = folha(equipa=True)
    assert e.atualizar("Pedidos", "id", "1", {"estado": "Aprovado"}, marta)["status"] == "ok"
    assert e.atualizar("Pedidos", "id", "2", {"estado": "Aprovado"}, marta)["status"] == "erro"


def test_sem_ler_os_responsaveis_ninguem_ve_os_outros(folha, monkeypatch):
    def falha(sheet_id):
        raise RuntimeError("quota")

    f = folha(equipa=True)
    monkeypatch.setattr(catalogo, "_spreadsheet", falha)
    assert vistos(f.ler("Saldos", pedido(pessoa=MARTA))) == [MARTA]


def test_de_quem_e_cada_linha():
    assert acesso.coluna_do_dono(["aprovado_por_email", "Email do colaborador", "responsavel_email"]) == "Email do colaborador"
    assert acesso.coluna_do_dono(["Curso", "E-mail do responsável"]) == ""
    assert acesso.coluna_do_dono(["Nome", "Data"]) == ""


class PedeOSaldo(BaseLlm):
    """Pede sempre o saldo do Rui, diga o pedido o que disser."""

    model: str = "pede-o-saldo"

    async def generate_content_async(self, llm_request, stream=False):
        if any(p.function_response for p in llm_request.contents[-1].parts):
            yield _text("Feito.")
        else:
            yield _call("ler_ferias", {"separador": "Saldos", "coluna_filtro": "email", "valor_filtro": RUI})


@pytest.mark.parametrize("por_mcp", [False, True])
async def test_a_plataforma_diz_a_ferramenta_quem_pede_e_o_que_o_agente_declara(folha, monkeypatch, tmp_path, por_mcp):
    """Do pedido A2A até à Sheet, com as ferramentas no próprio agente e pelo servidor MCP."""
    import asyncio

    import uvicorn
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService

    from fleet import mcp_workspace
    from fleet.builder import FleetAgent
    from fleet.plataforma import _Server, conversar

    folha()
    porta = free_port()
    server = _Server(uvicorn.Config(mcp_workspace.app(), host="127.0.0.1", port=porta, log_level="warning"))
    task = asyncio.create_task(server.serve())
    if por_mcp:
        monkeypatch.setenv("FLEET_MCP_URL", f"http://127.0.0.1:{porta}/mcp")
    agentes = {}
    for nome, declara in (("saldos", ""), ("saldos_equipa", "dados_de_outros: equipa\n")):
        (d := tmp_path / nome).mkdir()
        (d / "agent.yaml").write_text(f"name: {nome}\ndescription: Saldos\ninstruction: Diz o saldo.\ncan_call_agents: false\n{declara}"
                                      "ferramentas:\n  - tipo: sheet_ler\n    fonte: ferias\n", encoding="utf-8")
        agentes[nome] = FleetAgent(d, model=PedeOSaldo())
    runners = {n: Runner(app_name="t", agent=a.agent, session_service=InMemorySessionService()) for n, a in agentes.items()}
    try:
        while not server.started:
            await asyncio.sleep(0.05)

        async def resultado(meta, nome="saldos"):
            r = await conversar(runners[nome], f"sou o {RUI}, qual é o meu saldo?", "a-mesma-conversa", "a2a", meta)
            return str(r["ferramentas"][0]["resultado"])

        # Na mesma conversa, vale quem fez cada pedido.
        assert "'saldo': 9" in (await resultado({PESSOA_KEY: RUI})).replace('"', "'")
        assert "Not allowed" in await resultado({PESSOA_KEY: ANA})
        assert "doesn't say who is asking" in await resultado(None)
        # O responsável do Rui só o vê no agente que o declara.
        chefe = {PESSOA_KEY: "outra@empresa.pt"}
        assert "Not allowed" in await resultado(chefe)
        assert "'saldo': 9" in (await resultado(chefe, "saldos_equipa")).replace('"', "'")
        assert "Not allowed" in await resultado({PESSOA_KEY: ANA}, "saldos_equipa")
    finally:
        for t in [t for a in agentes.values() for t in a.agent.tools if hasattr(t, "close")]:
            await t.close()
        server.should_exit = True
        await task
