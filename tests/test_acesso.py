"""Os dados de uma pessoa são só para ela e para o responsável dela."""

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

    def abrir(stage=catalogo.STAGE_PRODUCAO):
        fns = catalogo.construir([{"tipo": t, "fonte": "ferias"} for t in ("sheet_ler", "sheet_acrescentar", "sheet_atualizar")],
                                 catalogo.Contexto("agente", stage))
        return SimpleNamespace(ler=fns[0], acrescentar=fns[1], atualizar=fns[2], folhas=folhas)

    return abrir


def vistos(r):
    return [x["email"] for x in r["linhas"]]


def test_cada_um_ve_o_seu_e_o_responsavel_ve_os_da_equipa(folha):
    f = folha()
    ana, marta, rui = (pedido(pessoa=p) for p in (f"Ana <{ANA.upper()}>", MARTA, RUI))
    assert vistos(f.ler("Saldos", ana, "email", ANA)) == [ANA]
    assert vistos(f.ler("Saldos", marta, "email", ANA)) == [ANA]
    assert vistos(f.ler("Saldos", marta)) == [ANA, MARTA]
    # O colega não vê nada, nem se há dados, seja qual for a forma de os pedir.
    recusa = f.ler("Saldos", ana, "email", RUI)
    assert recusa["status"] == "erro" and recusa == f.ler("Saldos", ana, "email", "ninguem@empresa.pt")
    assert f.ler("Saldos", rui, "email", ANA)["status"] == "erro"
    r = f.ler("Saldos", ana)
    assert vistos(r) == [ANA] and r["total"] == 1 and r["aviso"]
    r = f.ler("Saldos", ana, "saldo", "9")
    assert r["linhas"] == [] and r["total"] == 0 and r["aviso"]
    assert vistos(f.ler("Colaboradores", ana, "responsavel_email", MARTA)) == []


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
    # Um teste que diz quem pede segue a regra; um passo de um processo, não.
    assert vistos(folha("teste").ler("Saldos", pedido(pessoa=ANA))) == [ANA]
    assert folha().ler("Saldos", pedido(pessoa=ANA, passo="2"))["total"] == 3


def test_nao_se_muda_o_que_nao_se_ve(folha):
    f = folha()
    ana, marta = pedido(pessoa=ANA), pedido(pessoa=MARTA)
    assert f.atualizar("Pedidos", "id", "2", {"estado": "Cancelado"}, ana)["status"] == "erro"
    assert f.atualizar("Pedidos", "id", "2", {"email": ANA}, ana)["status"] == "erro"
    assert not f.folhas["Pedidos"].mudadas
    assert f.atualizar("Pedidos", "id", "1", {"estado": "Aprovado"}, marta)["status"] == "ok"
    assert f.acrescentar("Pedidos", {"id": 3, "email": ANA, "estado": "Pendente"}, ana)["status"] == "ok"
    # Ninguém se põe como responsável de um colega para lhe ver os dados.
    assert f.acrescentar("Colaboradores", {"email": RUI, "nome": "Rui", "responsavel_email": ANA}, ana)["status"] == "erro"
    assert not f.folhas["Colaboradores"].novas


def test_sem_ler_os_responsaveis_ninguem_ve_os_outros(folha, monkeypatch):
    def falha(sheet_id):
        raise RuntimeError("quota")

    f = folha()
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
async def test_a_plataforma_diz_a_ferramenta_quem_pede(folha, monkeypatch, tmp_path, por_mcp):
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
    d = tmp_path / "saldos"
    d.mkdir()
    (d / "agent.yaml").write_text("name: saldos\ndescription: Saldos\ninstruction: Diz o saldo.\ncan_call_agents: false\n"
                                  "ferramentas:\n  - tipo: sheet_ler\n    fonte: ferias\n", encoding="utf-8")
    agente = FleetAgent(d, model=PedeOSaldo())
    runner = Runner(app_name="t", agent=agente.agent, session_service=InMemorySessionService())
    try:
        while not server.started:
            await asyncio.sleep(0.05)

        async def resultado(meta):
            r = await conversar(runner, f"sou o {RUI}, qual é o meu saldo?", "a-mesma-conversa", "a2a", meta)
            return str(r["ferramentas"][0]["resultado"])

        # Na mesma conversa, vale quem fez cada pedido.
        assert "'saldo': 9" in (await resultado({PESSOA_KEY: RUI})).replace('"', "'")
        assert "Not allowed" in await resultado({PESSOA_KEY: ANA})
        assert "doesn't say who is asking" in await resultado(None)
    finally:
        for t in agente.agent.tools:
            if hasattr(t, "close"):
                await t.close()
        server.should_exit = True
        await task
