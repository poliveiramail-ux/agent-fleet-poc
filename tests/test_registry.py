from fastapi.testclient import TestClient

from registry import app as registry_module

client = TestClient(registry_module.app)


def card(name, tags, description="agente de teste"):
    return {
        "name": name,
        "description": description,
        "version": "0.1.0",
        "supportedInterfaces": [
            {"url": f"http://localhost/{name}/", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
        ],
        "capabilities": {},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [{"id": name, "name": name, "description": description, "tags": tags}],
    }


def setup_function():
    registry_module._agents.clear()


def test_register_and_get():
    assert client.post("/agents", json=card("agente_ferias", ["férias"])).status_code == 200
    r = client.get("/agents/agente_ferias")
    assert r.status_code == 200
    assert r.json()["card"]["name"] == "agente_ferias"
    assert r.json()["active"] is True


def test_search_by_capability_ignores_accents_and_ranks_tags():
    client.post("/agents", json=card("agente_ferias", ["férias", "ausências"]))
    client.post("/agents", json=card("agente_juridico", ["código do trabalho"], "fala de férias na lei"))
    results = client.get("/agents/search", params={"q": "ferias"}).json()
    assert [r["card"]["name"] for r in results] == ["agente_ferias", "agente_juridico"]


def test_invalid_card_rejected():
    assert client.post("/agents", json={"description": "sem nome"}).status_code == 422


def test_stale_agents_hidden(monkeypatch):
    client.post("/agents", json=card("agente_velho", ["teste"]))
    monkeypatch.setattr(registry_module, "TTL_SECONDS", -1)
    assert client.get("/agents").json() == []
    assert client.get("/agents/search", params={"q": "teste"}).json() == []
    assert len(client.get("/agents", params={"include_stale": True}).json()) == 1


def test_unregister():
    client.post("/agents", json=card("agente_x", ["x"]))
    client.delete("/agents/agente_x")
    assert client.get("/agents/agente_x").status_code == 404


def test_o_nome_do_agente_nao_conta_na_pesquisa():
    client.post("/agents", json=card("ferias", ["viagens de grupo"], "reserva autocarros"))
    client.post("/agents", json=card("agente_x", ["saldo de férias"], "consulta saldos"))
    results = client.get("/agents/search", params={"q": "férias"}).json()
    assert [r["card"]["name"] for r in results] == ["agente_x"]
