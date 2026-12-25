"""Pendentes que não chegaram à Sheet: ficam no ficheiro local e seguem mais tarde."""

import time

import pytest

from fleet import pendentes


class Folha:
    def __init__(self):
        self.linhas, self.em_baixo = [], False

    def append_row(self, linha, **_):
        self.append_rows([linha])

    def append_rows(self, linhas, **_):
        if self.em_baixo:
            raise RuntimeError("429")
        self.linhas += linhas


@pytest.fixture
def folha(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_PENDENTES_FILE", str(tmp_path / "pendentes.csv"))
    f = Folha()
    monkeypatch.setattr(pendentes, "_separador", lambda: f)
    monkeypatch.setattr(pendentes.definicoes, "aprovadores_sheet_id", lambda: "sheet")
    return f


def test_o_que_nao_chegou_a_sheet_segue_mais_tarde_uma_so_vez(folha, tmp_path):
    folha.em_baixo = True
    pendentes.registar(pendentes.SEM_DONO, "Férias", "principal", "salário, \"quando\"?", "p-1")
    assert pendentes.enviar_guardados() == 0
    assert [l["processo"] for l in pendentes.listar_locais()] == ["p-1"]

    folha.em_baixo = False
    assert pendentes.enviar_guardados() == 1
    assert pendentes.enviar_guardados() == 0
    assert [linha[1:] for linha in folha.linhas] == [["sem_dono", "Férias", "principal", "salário, \"quando\"?", "aberto", "p-1"]]
    assert list(tmp_path.iterdir()) == []


def test_um_envio_interrompido_recupera_se(folha, tmp_path):
    folha.em_baixo = True
    pendentes.registar(pendentes.TRIAGEM, "Férias", "principal", "x", "p-2")
    folha.em_baixo = False
    guardado = tmp_path / "pendentes.csv"
    recente = guardado.rename(tmp_path / f"pendentes.{int(time.time())}-a.a-enviar")
    assert pendentes.enviar_guardados() == 0  # outro processo pode estar a enviá-lo
    recente.rename(tmp_path / f"pendentes.{int(time.time()) - 3600}-a.a-enviar")
    assert pendentes.enviar_guardados() == 1


def test_sem_sheet_ficam_no_ficheiro(folha, monkeypatch):
    folha.em_baixo = True
    pendentes.registar(pendentes.SEM_DONO, "Férias", "principal", "x", "p-3")
    monkeypatch.setattr(pendentes.definicoes, "aprovadores_sheet_id", lambda: "")
    assert pendentes.enviar_guardados() == 0
    assert len(pendentes.listar_locais()) == 1
