"""Menu Administration: trocar a Sheet de aprovadores no portal, sem editar o .env."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from fleet import aprovadores, definicoes, permissoes

ANTIGA, NOVA, SEM_APROVADOR = "a" * 44, "n" * 44, "s" * 44
SHEETS = {
    ANTIGA: [{"area": "Férias", "aprovador": "Pedro", "suplente": "", "ativo": "sim"}],
    NOVA: [
        {"area": "Compras", "aprovador": "Marta", "suplente": "", "ativo": "sim"},
        {"area": "Arquivo", "aprovador": "Rui", "suplente": "", "ativo": "não"},
    ],
    SEM_APROVADOR: [{"area": "Compras", "aprovador": "", "suplente": "", "ativo": "sim"}],
}


@pytest.fixture
def portal(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_HOME", str(tmp_path))
    monkeypatch.setenv("APROVADORES_SHEET_ID", ANTIGA)
    monkeypatch.setattr(aprovadores, "ler_sheet", lambda sheet_id: SHEETS[sheet_id])
    aprovadores.limpar_cache()
    permissoes.limpar_cache()
    from fleet.portal import create_app

    sincronizacoes = []

    async def sincronizar():
        sincronizacoes.append(1)

    plataforma = SimpleNamespace(instancias={}, erros={}, registry_url="", sincronizar=sincronizar)
    cliente = TestClient(create_app(plataforma, "gemini-3.5-flash"))
    cliente.sincronizacoes = sincronizacoes
    yield cliente
    aprovadores.limpar_cache()
    permissoes.limpar_cache()


def test_trocar_a_sheet_vale_logo_e_fica_registado(portal):
    r = portal.get("/api/admin").json()["aprovadores"]
    assert r["origem"] == "env" and ANTIGA in r["url"] and r["areas"][0]["aprovador"] == "Pedro"

    r = portal.post("/api/admin/aprovadores", json={
        "sheet": f"https://docs.google.com/spreadsheets/d/{NOVA}/edit?gid=0#gid=0", "por": "Pedro"})
    assert r.status_code == 200, r.text
    dados = r.json()
    assert dados["aprovadores"]["origem"] == "portal"
    assert [a["area"] for a in dados["aprovadores"]["areas"]] == ["Compras"]  # as inativas não contam
    assert dados["historico"][0]["por"] == "Pedro" and ANTIGA in dados["historico"][0]["de"]
    assert portal.sincronizacoes
    assert aprovadores.pode_aprovar("Compras", "Marta") and not aprovadores.pode_aprovar("Férias", "Pedro")


def test_outro_contentor_larga_a_lista_antiga(portal):
    """O executor tem a lista em memória: ao ver outro id em definicoes.json, lê a Sheet nova."""
    assert aprovadores.autorizados("Férias") == ["Pedro"]
    definicoes.mudar_aprovadores(NOVA, "Pedro")  # sem limpar a cache dos aprovadores
    assert aprovadores.autorizados("Férias") == [] and aprovadores.autorizados("Compras") == ["Marta"]


@pytest.mark.parametrize("sheet,por,erro", [
    (NOVA, " ", "Enter your name"),
    ("a minha sheet", "Pedro", "not a Google Sheet link"),
    ("x" * 44, "Pedro", "Could not open that Sheet"),
    (SEM_APROVADOR, "Pedro", "no active area with an approver"),
])
def test_uma_sheet_que_nao_serve_nao_muda_nada(portal, sheet, por, erro):
    r = portal.post("/api/admin/aprovadores", json={"sheet": sheet, "por": por})
    assert r.status_code == 400 and erro in r.json()["detail"]
    assert definicoes.aprovadores_sheet_id() == ANTIGA
    assert portal.get("/api/admin").json()["historico"] == []


def test_o_criador_conhece_os_menus_que_existem(portal):
    """Se um menu mudar no portal, a descrição que o criador dá às pessoas tem de mudar também."""
    import re

    from fleet.criador import INSTRUCAO

    menus = re.findall(r'<span class="rotulo">(.+?)</span>', portal.get("/").text)
    assert menus == ["Agents", "Processes", "Tests", "Pending", "Monitoring", "Administration"]
    descricao = INSTRUCAO.split("THE PORTAL, exactly as it is")[1]
    assert all(m in descricao for m in menus)
