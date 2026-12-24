"""O registo local de eventos, escrito por vários agentes ao mesmo tempo."""

import csv

from fleet.events import EventLogger


def test_varios_agentes_ao_mesmo_tempo_nao_perdem_eventos(tmp_path, monkeypatch):
    ficheiro = tmp_path / "registo" / "events.csv"
    monkeypatch.setenv("FLEET_EVENTS_BACKEND", "local")
    monkeypatch.setenv("FLEET_EVENTS_FILE", str(ficheiro))
    agentes = [EventLogger(f"agente_{i}") for i in range(12)]
    for n in range(20):
        for a in agentes:
            a.log("pedido_recebido", str(n), process_id="proc-1")
    for a in agentes:
        a.flush()
    with ficheiro.open(encoding="utf-8") as f:
        linhas = list(csv.DictReader(f))
    assert {(e["agente"], e["detalhe"]) for e in linhas} == {(a.agent_name, str(n)) for a in agentes for n in range(20)}
    assert len(linhas) == 240  # e um só cabeçalho
