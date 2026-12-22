"""Nome de serviço nos rastos: o do processo, não o do primeiro agente construído."""

from __future__ import annotations

import pytest

from fleet import cli, telemetry


@pytest.fixture(autouse=True)
def limpo(monkeypatch):
    monkeypatch.delenv("FLEET_SERVICE_NAME", raising=False)
    monkeypatch.setattr(telemetry, "_processo", "")


@pytest.mark.parametrize("cmd, modulo, nome", [
    ("executor", "fleet.executor", "fleet-executor"),
    ("portal", "fleet.plataforma", "fleet-portal"),
    ("arrancar", "fleet.plataforma", "fleet"),
])
def test_processo_com_varios_agentes(monkeypatch, cmd, modulo, nome):
    monkeypatch.setattr(f"{modulo}.main", lambda *a, **k: None)
    cli.main([cmd])
    monkeypatch.setattr(telemetry, "_configured", False)
    criados = []
    monkeypatch.setattr(telemetry.trace, "set_tracer_provider", criados.append)
    monkeypatch.setattr(telemetry.HTTPXClientInstrumentor, "instrument", lambda self: None)
    monkeypatch.setenv("FLEET_TRACE_EXPORTER", "none")
    telemetry.setup_tracing("duvidas_codigo_trabalho")
    assert criados[0].resource.attributes["service.name"] == nome


def test_agente_sozinho_e_nome_escolhido(monkeypatch):
    assert telemetry.nome_do_servico("agente_a") == "agente_a"
    monkeypatch.setenv("FLEET_SERVICE_NAME", "outro")
    assert telemetry.nome_do_servico("agente_a") == "outro"
