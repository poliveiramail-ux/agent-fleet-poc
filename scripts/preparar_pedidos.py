"""Cria a Sheet dos pedidos à espera (fleet/espera.py), no Drive da conta do RH.

    RH-Agentes/Dados/Pedidos-a-espera   Google Sheet, separadores Pedidos e Perguntas

Uso (na raiz do repositório, com o token OAuth da conta do RH):

    python scripts/preparar_pedidos.py

Se a Sheet já existir, usa essa e só cria o separador que faltar. O id fica em definicoes.json, na pasta da
plataforma (FLEET_HOME): não é preciso mexer no .env. A folha junta pedidos de várias pessoas, por isso não se
partilha: só a conta da plataforma e quem a administra a devem poder abrir.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fleet import definicoes, espera  # noqa: E402
from fleet.google_workspace import SCOPE_DRIVE, SCOPE_SHEETS, google_credentials  # noqa: E402
from preparar_dados_rh import SHEET, find, folder  # noqa: E402

NOME = "Pedidos-a-espera"


def main() -> None:
    import gspread

    google_credentials(SCOPE_SHEETS, SCOPE_DRIVE)
    dados = folder("Dados", folder("RH-Agentes", None))
    gc = gspread.authorize(google_credentials(SCOPE_SHEETS))
    sheet_id = find(NOME, SHEET, dados)
    sh = gc.open_by_key(sheet_id) if sheet_id else gc.create(NOME, folder_id=dados)
    existem = {w.title for w in sh.worksheets()}
    for separador, colunas in espera.COLUNAS.items():
        if separador in existem:
            print(f"  {separador}: already exists (not changed)")
            continue
        ws = sh.add_worksheet(title=separador, rows=500, cols=len(colunas))
        ws.update([list(colunas.values())], value_input_option="RAW")
        ws.freeze(rows=1)
        ws.format("1:1", {"textFormat": {"bold": True}})
        print(f"  {separador}: created")
    if not sheet_id:
        sh.del_worksheet(next(w for w in sh.worksheets() if w.title not in espera.COLUNAS))  # o separador vazio com que nasce
    definicoes.mudar_pedidos(sh.id)
    print(f"\nSheet: {definicoes.url_da_sheet(sh.id)}")


if __name__ == "__main__":
    main()
