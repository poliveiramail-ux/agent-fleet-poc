"""Cache das definições lidas do disco (fleet/cache_ficheiros.py)."""

from __future__ import annotations

from fleet import cache_ficheiros


def test_le_uma_vez_e_ve_alteracoes(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_CACHE_FICHEIROS", "10")
    f = tmp_path / "agent.yaml"
    f.write_text("name: a\nlista: [1]\n", encoding="utf-8")
    lidos = []
    original = cache_ficheiros._texto
    monkeypatch.setattr(cache_ficheiros, "_texto", lambda p: lidos.append(p) or original(p))

    d = cache_ficheiros.ler_yaml(f)
    d["lista"].append(2)  # quem altera a cópia não estraga a cache
    assert cache_ficheiros.ler_yaml(f) == {"name": "a", "lista": [1]}
    assert len(lidos) == 1

    # Escrita feita pela plataforma: limpar() e a alteração vê-se logo.
    f.write_text("name: b\n", encoding="utf-8")
    cache_ficheiros.limpar()
    assert cache_ficheiros.ler_yaml(f) == {"name": "b"}

    # Passado o tempo da cache, um stat diz se mudou; se não mudou, não se volta a ler.
    monkeypatch.setenv("FLEET_CACHE_FICHEIROS", "-1")  # entradas já expiradas
    assert cache_ficheiros.ler_yaml(f) == {"name": "b"}  # com 0 ou menos lê sempre
    monkeypatch.setenv("FLEET_CACHE_FICHEIROS", "10")
    cache_ficheiros._dados[("yaml", str(f))] = (0.0, cache_ficheiros._assinatura(f), {"name": "b"})
    antes = len(lidos)
    assert cache_ficheiros.ler_yaml(f) == {"name": "b"}
    assert len(lidos) == antes


def test_memo_e_desligar(monkeypatch):
    monkeypatch.setenv("FLEET_CACHE_FICHEIROS", "10")
    contas = []
    assert cache_ficheiros.memo(("x",), lambda: contas.append(1) or [1]) == [1]
    assert cache_ficheiros.memo(("x",), lambda: contas.append(1) or [1]) == [1]
    assert len(contas) == 1
    monkeypatch.setenv("FLEET_CACHE_FICHEIROS", "0")
    cache_ficheiros.memo(("x",), lambda: contas.append(1) or [1])
    assert len(contas) == 2
