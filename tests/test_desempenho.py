"""Limites que evitam voltas inúteis ao modelo: raciocínio e pesquisas no registo."""

from __future__ import annotations

from types import SimpleNamespace

from fleet import a2a_tools, registry_client
from fleet.builder import config_raciocinio, raciocinio_de


def test_raciocinio_por_omissao(monkeypatch):
    monkeypatch.delenv("FLEET_RACIOCINIO", raising=False)
    monkeypatch.delenv("FLEET_RACIOCINIO_ENCAMINHAR", raising=False)
    assert raciocinio_de("gemini-3.5-flash", encaminha=True) == "minimal"
    assert raciocinio_de("gemini-3.5-flash", encaminha=False) == "low"
    assert raciocinio_de("gemini-3.5-flash", encaminha=False, escolhido="high") == "high"
    # Outros modelos e "auto": não se mexe.
    assert raciocinio_de("anthropic/claude-sonnet-5-5", encaminha=True) is None
    assert raciocinio_de("gemini-3.5-flash", encaminha=False, escolhido="auto") is None
    monkeypatch.setenv("FLEET_RACIOCINIO", "medium")
    cfg = config_raciocinio("gemini-3.5-flash", encaminha=False)
    assert cfg.thinking_config.thinking_level.value == "MEDIUM"


async def test_limite_de_pesquisas_por_pedido(monkeypatch):
    chamadas = []

    async def search(q, stages):
        chamadas.append(q)
        return []

    monkeypatch.setattr(registry_client, "search", search)
    monkeypatch.setattr(a2a_tools, "MAX_PESQUISAS", 3)
    find_agents, *_ = a2a_tools.make_a2a_tools()
    ctx = SimpleNamespace(state={}, invocation_id="inv-1", agent_name="principal_rh")
    for i in range(5):
        r = await find_agents(f"area {i}", ctx)
    assert len(chamadas) == 3
    assert r["status"] == "error" and "limit" in r["error"]
    # Um pedido novo volta a poder pesquisar.
    ctx.invocation_id = "inv-2"
    assert (await find_agents("outra", ctx))["status"] == "ok"
