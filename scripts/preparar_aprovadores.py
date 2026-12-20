"""Cria a Sheet dos aprovadores autorizados por área, no Drive da conta do RH.

    RH-Agentes/Dados/Aprovadores   Google Sheet, separador Areas:
        area | descricao | aprovador | email | suplente | ativo

O agente criador pergunta a área a quem cria um agente ou skill e usa o aprovador
dessa área. Na aprovação, o portal volta a ler esta Sheet: só o aprovador (ou o
suplente) que lá estiver nesse momento pode passar o agente ou skill a produção.

Uso (na raiz do repositório, com o token OAuth da conta do RH):

    python scripts/preparar_aprovadores.py
    python scripts/preparar_aprovadores.py --aprovador "Pedro"   # nome nas linhas de exemplo
    python scripts/preparar_aprovadores.py --ferramentas          # + separador Ferramentas

--ferramentas cria o separador Ferramentas (permissões de ferramentas por área,
fleet/permissoes.py), com as ferramentas que os agentes já existentes usam, confirmadas
em nome do --aprovador. A partir daí, ferramentas novas numa área precisam de uma linha
confirmada pelo aprovador dela. Sem este separador, o protótipo não restringe.

No fim mostra a linha a pôr no .env (APROVADORES_SHEET_ID). Se a Sheet já existir,
não é alterada. Edite-a no Google Sheets para pôr os aprovadores reais.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fleet.google_workspace import SCOPE_DRIVE, SCOPE_SHEETS, google_credentials  # noqa: E402
from preparar_dados_rh import SHEET, find, folder  # noqa: E402

CABECALHO = ["area", "descricao", "aprovador", "email", "suplente", "ativo"]
AREAS = [
    ("Férias e ausências", "Pedidos, saldos e planeamento de férias; outras ausências"),
    ("Faltas e justificações", "Registo e justificação de faltas"),
    ("Jurídico laboral", "Dúvidas sobre o Código do Trabalho e regras legais"),
    ("Receção de pedidos", "Caixa de email do RH, triagem e encaminhamento"),
    ("Recrutamento", "Vagas, candidaturas e entrevistas"),
    ("Formação", "Planos e pedidos de formação"),
    ("Processamento salarial", "Salários, subsídios e descontos"),
]


def main() -> None:
    parser = argparse.ArgumentParser(description="Cria a Sheet de aprovadores por área")
    parser.add_argument("--aprovador", default="Pedro", help="nome a pôr como aprovador nas linhas de exemplo")
    parser.add_argument("--ferramentas", action="store_true", help="cria o separador Ferramentas")
    args = parser.parse_args()

    import gspread

    google_credentials(SCOPE_SHEETS, SCOPE_DRIVE)
    root = folder("RH-Agentes", None)
    dados = folder("Dados", root)
    sheet_id = find("Aprovadores", SHEET, dados)
    if sheet_id:
        print("  Aprovadores: já existe (não foi alterada)")
    else:
        gc = gspread.authorize(google_credentials(SCOPE_SHEETS))
        sh = gc.create("Aprovadores", folder_id=dados)
        ws = sh.sheet1
        ws.update_title("Areas")
        ws.update([CABECALHO, *[[a, d, args.aprovador, "", "", "sim"] for a, d in AREAS]], value_input_option="RAW")
        ws.freeze(rows=1)
        ws.format("1:1", {"textFormat": {"bold": True}})
        sheet_id = sh.id
        print("  Aprovadores: criada com áreas de exemplo")
    if args.ferramentas:
        criar_ferramentas(sheet_id, args.aprovador)
    print("\nPonha no .env:")
    print(f"APROVADORES_SHEET_ID={sheet_id}")
    print(f"\nSheet: https://docs.google.com/spreadsheets/d/{sheet_id}/edit")


def criar_ferramentas(sheet_id: str, aprovador: str) -> None:
    import gspread

    from fleet import ciclo
    from fleet.permissoes import COLUNAS, SEPARADOR

    sh = gspread.authorize(google_credentials(SCOPE_SHEETS)).open_by_key(sheet_id)
    if SEPARADOR in [w.title for w in sh.worksheets()]:
        print(f"  {SEPARADOR}: já existe (não foi alterado)")
        return
    linhas = set()
    for c in ciclo.listar(ciclo.AGENTE):
        if c.area and c.estado() != ciclo.RETIRADO:
            for f in c.ferramentas:
                linhas.add((c.area, f.get("tipo", ""), f.get("fonte", "")))
    ws = sh.add_worksheet(title=SEPARADOR, rows=200, cols=len(COLUNAS))
    ws.update([COLUNAS, *[[a, t, f, aprovador] for a, t, f in sorted(linhas)]], value_input_option="RAW")
    ws.freeze(rows=1)
    print(f"  {SEPARADOR}: criado com {len(linhas)} permissões dos agentes existentes")


if __name__ == "__main__":
    main()
