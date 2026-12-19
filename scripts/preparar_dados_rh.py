"""Prepara os dados do cenário de RH no Drive da conta do RH (pmai.demo.mail@gmail.com).

Cria, se ainda não existirem:

    RH-Agentes/
      Dados/
        Ferias              Google Sheet: Colaboradores, Saldos, Pedidos, Feriados
      Knowledge-Base/
        01-ferias, 02-faltas, 03-feriados   Google Docs (de dados-exemplo/knowledge-base/)

Uso (na raiz do repositório, com o token OAuth da conta do RH):

    python scripts/preparar_dados_rh.py
    python scripts/preparar_dados_rh.py --email-teste o.meu.email@gmail.com
    python scripts/preparar_dados_rh.py --atualizar-kb     # volta a enviar os documentos

--email-teste acrescenta um colaborador com esse email, para poder testar os
agentes enviando emails para a caixa do RH a partir dessa conta.

No fim mostra as linhas a pôr no .env (FERIAS_SHEET_ID e KB_FOLDER_ID).
Se o token não tiver permissão para o Drive, corra antes:
    python -m fleet.google_auth --client-secret client_secret.json
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from fleet.google_workspace import (  # noqa: E402
    SCOPE_DRIVE,
    SCOPE_SHEETS,
    drive_service,
    google_credentials,
)

FOLDER = "application/vnd.google-apps.folder"
SHEET = "application/vnd.google-apps.spreadsheet"
DOC = "application/vnd.google-apps.document"
KB_SOURCE = REPO / "dados-exemplo" / "knowledge-base"

# --- dados de exemplo (empresa fictícia) -------------------------------------
COLABORADORES = [
    # email, nome, equipa, responsável, data de admissão
    ("ana.silva@empresa-demo.pt", "Ana Silva", "Comercial", "rui.costa@empresa-demo.pt", "2019-03-01"),
    ("bruno.santos@empresa-demo.pt", "Bruno Santos", "Tecnologia", "marta.lopes@empresa-demo.pt", "2021-09-15"),
    ("carla.ferreira@empresa-demo.pt", "Carla Ferreira", "Financeiro", "rui.costa@empresa-demo.pt", "2017-01-09"),
    ("diogo.pereira@empresa-demo.pt", "Diogo Pereira", "Tecnologia", "marta.lopes@empresa-demo.pt", "2026-05-04"),
    ("marta.lopes@empresa-demo.pt", "Marta Lopes", "Tecnologia", "rui.costa@empresa-demo.pt", "2015-06-01"),
    ("rui.costa@empresa-demo.pt", "Rui Costa", "Direção", "", "2012-02-01"),
]

# email, ano, dias de direito, dias transitados do ano anterior
SALDOS = [
    ("ana.silva@empresa-demo.pt", 2026, 22, 2),
    ("bruno.santos@empresa-demo.pt", 2026, 22, 0),
    ("carla.ferreira@empresa-demo.pt", 2026, 25, 0),
    ("diogo.pereira@empresa-demo.pt", 2026, 14, 0),  # ano de admissão: 2 dias x 7 meses (maio a dezembro, contrato desde 4 de maio)
    ("marta.lopes@empresa-demo.pt", 2026, 22, 3),
    ("rui.costa@empresa-demo.pt", 2026, 22, 0),
    ("ana.silva@empresa-demo.pt", 2027, 22, 0),
    ("bruno.santos@empresa-demo.pt", 2027, 22, 0),
    ("carla.ferreira@empresa-demo.pt", 2027, 25, 0),
    ("diogo.pereira@empresa-demo.pt", 2027, 22, 0),
    ("marta.lopes@empresa-demo.pt", 2027, 22, 0),
    ("rui.costa@empresa-demo.pt", 2027, 22, 0),
]

# email, início, fim, estado, observações
PEDIDOS = [
    ("ana.silva@empresa-demo.pt", "2026-04-06", "2026-04-10", "Aprovado", "Semana a seguir à Páscoa"),
    ("ana.silva@empresa-demo.pt", "2026-08-03", "2026-08-21", "Aprovado", ""),
    ("bruno.santos@empresa-demo.pt", "2026-07-13", "2026-07-31", "Aprovado", ""),
    ("bruno.santos@empresa-demo.pt", "2026-12-28", "2026-12-31", "Aprovado", ""),
    ("carla.ferreira@empresa-demo.pt", "2026-06-01", "2026-06-12", "Aprovado", "Inclui feriados de 4 e 10 de junho"),
    ("carla.ferreira@empresa-demo.pt", "2026-09-07", "2026-09-18", "Aprovado", ""),
    ("diogo.pereira@empresa-demo.pt", "2026-12-21", "2026-12-24", "Pendente", "Primeiras férias (contrato desde maio)"),
    ("marta.lopes@empresa-demo.pt", "2026-08-10", "2026-08-28", "Aprovado", ""),
    ("marta.lopes@empresa-demo.pt", "2027-02-08", "2027-02-12", "Pendente", "Carnaval"),
    ("rui.costa@empresa-demo.pt", "2026-08-17", "2026-08-31", "Aprovado", ""),
    ("rui.costa@empresa-demo.pt", "2027-04-26", "2027-04-30", "Rejeitado", "Coincide com fecho do trimestre"),
]


def easter(year: int) -> date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7  # noqa: E741
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def feriados(year: int) -> list[tuple[date, str, str]]:
    p = easter(year)
    fixed = [
        (1, 1, "Ano Novo"), (4, 25, "Dia da Liberdade"), (5, 1, "Dia do Trabalhador"),
        (6, 10, "Dia de Portugal"), (8, 15, "Assunção de Nossa Senhora"),
        (10, 5, "Implantação da República"), (11, 1, "Dia de Todos-os-Santos"),
        (12, 1, "Restauração da Independência"), (12, 8, "Imaculada Conceição"), (12, 25, "Natal"),
    ]
    days = [(date(year, m, d), n, "Obrigatório") for m, d, n in fixed]
    days += [
        (p - timedelta(days=2), "Sexta-Feira Santa", "Obrigatório"),
        (p, "Domingo de Páscoa", "Obrigatório"),
        (p + timedelta(days=60), "Corpo de Deus", "Obrigatório"),
        (p - timedelta(days=47), "Carnaval", "Facultativo"),
    ]
    return sorted(days)


def dias_uteis(inicio: str, fim: str) -> int:
    start, end = date.fromisoformat(inicio), date.fromisoformat(fim)
    holidays = {d for y in range(start.year, end.year + 1) for d, _, t in feriados(y) if t == "Obrigatório"}
    n, day = 0, start
    while day <= end:
        if day.weekday() < 5 and day not in holidays:
            n += 1
        day += timedelta(days=1)
    return n


# --- Drive ---------------------------------------------------------------------
def find(name: str, mime: str, parent: str | None) -> str | None:
    q = f"name = '{name}' and mimeType = '{mime}' and trashed = false"
    q += f" and '{parent}' in parents" if parent else " and 'root' in parents"
    files = drive_service().files().list(q=q, fields="files(id)", pageSize=5).execute()["files"]
    return files[0]["id"] if files else None


def folder(name: str, parent: str | None) -> str:
    existing = find(name, FOLDER, parent)
    if existing:
        print(f"  pasta {name}: já existe")
        return existing
    body = {"name": name, "mimeType": FOLDER, "parents": [parent] if parent else []}
    print(f"  pasta {name}: criada")
    return drive_service().files().create(body=body, fields="id").execute()["id"]


# --- Sheet de férias -------------------------------------------------------------
def create_ferias_sheet(parent: str, email_teste: str | None) -> str:
    import gspread

    gc = gspread.authorize(google_credentials(SCOPE_SHEETS))
    # en_GB: datas dd/mm/aaaa e fórmulas com vírgulas, qualquer que seja o idioma da conta.
    sh = gc.create("Ferias", folder_id=parent)
    sh.batch_update({"requests": [{"updateSpreadsheetProperties": {
        "properties": {"locale": "en_GB", "timeZone": "Europe/Lisbon"},
        "fields": "locale,timeZone"}}]})

    colaboradores = list(COLABORADORES)
    saldos = list(SALDOS)
    if email_teste:
        colaboradores.append((email_teste, "Colaborador de Teste", "Tecnologia", "marta.lopes@empresa-demo.pt", "2020-01-06"))
        saldos += [(email_teste, 2026, 22, 0), (email_teste, 2027, 22, 0)]

    ws = sh.sheet1
    ws.update_title("Colaboradores")
    ws.update([["email", "nome", "equipa", "responsavel_email", "data_admissao"], *map(list, colaboradores)],
              value_input_option="RAW")

    ws = sh.add_worksheet("Saldos", rows=100, cols=8)
    rows = [["email", "ano", "dias_direito", "dias_transitados", "dias_aprovados", "dias_pendentes", "saldo"]]
    for i, (email, ano, direito, trans) in enumerate(saldos, start=2):
        aprov = f'=SUMIFS(Pedidos!$G:$G,Pedidos!$B:$B,$A{i},Pedidos!$C:$C,$B{i},Pedidos!$H:$H,"Aprovado")'
        pend = f'=SUMIFS(Pedidos!$G:$G,Pedidos!$B:$B,$A{i},Pedidos!$C:$C,$B{i},Pedidos!$H:$H,"Pendente")'
        rows.append([email, ano, direito, trans, aprov, pend, f"=C{i}+D{i}-E{i}-F{i}"])

    ws_p = sh.add_worksheet("Pedidos", rows=500, cols=11)
    pedidos = [["id", "email", "ano", "nome", "data_inicio", "data_fim", "dias_uteis", "estado",
                "submetido_em", "process_id", "observacoes"]]
    nomes = {c[0]: c[1] for c in colaboradores}
    for n, (email, ini, fim, estado, obs) in enumerate(PEDIDOS, start=1):
        pedidos.append([f"F-{n:04d}", email, int(ini[:4]), nomes[email], ini, fim,
                        dias_uteis(ini, fim), estado, f"{ini[:4]}-01-15T10:00:00", "", obs])
    ws_p.update(pedidos, value_input_option="RAW")
    ws.update(rows, value_input_option="USER_ENTERED")

    ws_f = sh.add_worksheet("Feriados", rows=60, cols=3)
    fer = [["data", "feriado", "tipo"]]
    fer += [[d.isoformat(), n, t] for y in (2026, 2027) for d, n, t in feriados(y)]
    ws_f.update(fer, value_input_option="RAW")

    for w in sh.worksheets():
        w.freeze(rows=1)
        w.format("1:1", {"textFormat": {"bold": True}})
    return sh.id


# --- Knowledge base --------------------------------------------------------------
def upload_kb(parent: str, update: bool) -> None:
    from googleapiclient.http import MediaFileUpload

    for path in sorted(KB_SOURCE.glob("*.md")):
        existing = find(path.stem, DOC, parent)
        media = MediaFileUpload(str(path), mimetype="text/markdown", resumable=False)
        if existing and not update:
            print(f"  {path.stem}: já existe (use --atualizar-kb para substituir)")
            continue
        if existing:
            drive_service().files().update(fileId=existing, media_body=media).execute()
            print(f"  {path.stem}: atualizado")
        else:
            body = {"name": path.stem, "mimeType": DOC, "parents": [parent]}
            drive_service().files().create(body=body, media_body=media, fields="id").execute()
            print(f"  {path.stem}: criado (Google Doc)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepara a Sheet de férias e a base de conhecimento")
    parser.add_argument("--email-teste", help="acrescenta um colaborador com este email")
    parser.add_argument("--atualizar-kb", action="store_true", help="substitui os documentos da KB")
    args = parser.parse_args()

    google_credentials(SCOPE_SHEETS, SCOPE_DRIVE)  # falha cedo, com instruções, se faltar permissão
    print("Pastas:")
    root = folder("RH-Agentes", None)
    dados = folder("Dados", root)
    kb = folder("Knowledge-Base", root)

    print("Sheet de férias:")
    sheet_id = find("Ferias", SHEET, dados)
    if sheet_id:
        print("  Ferias: já existe (não foi alterada)")
    else:
        sheet_id = create_ferias_sheet(dados, args.email_teste)
        print("  Ferias: criada com dados de exemplo")

    print("Base de conhecimento:")
    upload_kb(kb, args.atualizar_kb)

    print("\nPonha no .env:")
    print(f"FERIAS_SHEET_ID={sheet_id}")
    print(f"KB_FOLDER_ID={kb}")
    print(f"\nSheet: https://docs.google.com/spreadsheets/d/{sheet_id}/edit")
    print(f"Base de conhecimento: https://drive.google.com/drive/folders/{kb}")


if __name__ == "__main__":
    main()
