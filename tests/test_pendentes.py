"""Pendentes que não chegaram à Sheet: ficam guardados na plataforma e seguem mais tarde."""

import os
import time
from concurrent.futures import ThreadPoolExecutor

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
    monkeypatch.setenv("FLEET_PENDENTES_DIR", str(tmp_path))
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
    (guardado,) = tmp_path.iterdir()
    parado = guardado.rename(guardado.with_suffix(".a-enviar"))
    assert pendentes.enviar_guardados() == 0  # outro processo pode estar a enviá-lo
    os.utime(parado, (time.time() - 3600,) * 2)
    assert pendentes.enviar_guardados() == 1


def test_sem_sheet_ficam_no_ficheiro(folha, monkeypatch):
    folha.em_baixo = True
    pendentes.registar(pendentes.SEM_DONO, "Férias", "principal", "x", "p-3")
    monkeypatch.setattr(pendentes.definicoes, "aprovadores_sheet_id", lambda: "")
    assert pendentes.enviar_guardados() == 0
    assert len(pendentes.listar_locais()) == 1


def test_uma_pessoa_ve_os_pedidos_sem_dono_e_fecha_os(folha, monkeypatch):
    class ComLeitura(Folha):
        leituras = 0

        def get_all_records(self, **_):
            self.leituras += 1
            return [dict(zip(pendentes.COLUNAS, linha)) for linha in self.linhas]

        def row_values(self, _):
            return pendentes.COLUNAS

        def update_cell(self, linha, coluna, valor):
            self.linhas[linha - 2][coluna - 1] = valor

    f = ComLeitura()
    monkeypatch.setattr(pendentes, "_separador", lambda: f)
    monkeypatch.setitem(pendentes._lidos, "sheet", None)
    pendentes.registar(pendentes.SEM_DONO, "", "rececao_chat", "um portátil", "p-1")
    pendentes.registar(pendentes.TRIAGEM, "Férias", "principal", "x", "p-2")
    pendentes.registar(pendentes.SEM_DONO, "Férias", "principal", "salário", "p-3")
    assert {p["detalhe"] for p in pendentes.sem_dono()} == {"um portátil", "salário"}
    pendentes.sem_dono()
    assert f.leituras == 1  # a Google limita as leituras por minuto

    p = next(p for p in pendentes.sem_dono() if p["processo"] == "p-1")
    pendentes.fechar(p["em"], p["processo"], p["detalhe"])
    assert [p["detalhe"] for p in pendentes.sem_dono()] == ["salário"]
    with pytest.raises(LookupError):
        pendentes.fechar(p["em"], "p-9", "outro")


def test_sem_sheet_fecha_se_no_ficheiro(folha, monkeypatch):
    folha.em_baixo = True
    pendentes.registar(pendentes.SEM_DONO, "", "rececao_chat", "um portátil", "p-1")
    monkeypatch.setattr(pendentes.definicoes, "aprovadores_sheet_id", lambda: "")
    (p,) = pendentes.sem_dono()
    pendentes.fechar(p["em"], p["processo"], p["detalhe"])
    assert pendentes.sem_dono() == [] and pendentes.listar_locais()[0]["estado"] == "fechado"


def test_registos_ao_mesmo_tempo_nao_se_perdem(folha):
    folha.em_baixo = True
    with ThreadPoolExecutor(10) as p:
        list(p.map(lambda i: pendentes.registar(pendentes.SEM_DONO, "", "rececao_chat", f"pedido {i}", f"p-{i}"), range(100)))
    assert {x["processo"] for x in pendentes.listar_locais()} == {f"p-{i}" for i in range(100)}
