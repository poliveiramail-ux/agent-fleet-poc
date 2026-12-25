"""Se a folha das permissões não se consegue ler, nunca se abre tudo (fleet/permissoes.py)."""

from __future__ import annotations

from types import SimpleNamespace

import gspread
import pytest

from fleet import definicoes, google_workspace, permissoes

LINHA = {"area": "Férias", "ferramenta": "sheet_ler", "fonte": "", "confirmado_por": "Pedro"}


@pytest.fixture
def folha(monkeypatch):
    estado = {"id": "folha-1", "erro": None}

    def abrir(_):
        def separador(_):
            if estado["erro"]:
                raise estado["erro"]
            return SimpleNamespace(get_all_records=lambda: [LINHA])
        return SimpleNamespace(worksheet=separador)

    monkeypatch.setattr(google_workspace, "open_spreadsheet", abrir)
    monkeypatch.setattr(definicoes, "aprovadores_sheet_id", lambda: estado["id"])
    monkeypatch.setattr(permissoes, "_ultima", {"sheet": None, "linhas": None})
    permissoes.limpar_cache()
    yield estado
    permissoes.limpar_cache()


LIMITE = RuntimeError("429: quota exceeded")


def test_valem_as_ultimas_permissoes_lidas(folha):
    assert permissoes.permitida("Férias", "sheet_ler") is True
    folha["erro"] = LIMITE
    permissoes.limpar_cache()  # como o portal faz antes de voltar a ler
    assert permissoes.permitida("Férias", "sheet_ler") is True
    assert permissoes.permitida("Férias", "gmail_enviar") is False


def test_sem_nenhuma_leitura_recusa_e_recupera(folha, monkeypatch):
    folha["erro"] = LIMITE
    assert permissoes.permitida("Férias", "sheet_ler") is False
    assert permissoes.permitida("Férias", "data_hoje") is True  # livre
    assert "couldn't be read" in permissoes.explicar("Férias", [{"tipo": "sheet_ler", "fonte": ""}])
    folha["erro"] = None
    monkeypatch.setattr(permissoes, "_renovar_em_fundo", permissoes._renovar)
    monkeypatch.setitem(permissoes._cache, "em", permissoes._cache["em"] - permissoes.REPETIR_SECONDS - 1)
    assert permissoes.permitida("Férias", "sheet_ler") is True


def test_as_permissoes_de_outra_folha_nao_servem(folha):
    assert permissoes.permitida("Férias", "sheet_ler") is True
    folha.update(id="folha-2", erro=LIMITE)
    assert permissoes.permitida("Férias", "sheet_ler") is False


def test_sem_o_separador_continua_sem_restricoes(folha):
    folha["erro"] = gspread.WorksheetNotFound("Ferramentas")
    assert permissoes.permitida("Férias", "sheet_ler") is None
