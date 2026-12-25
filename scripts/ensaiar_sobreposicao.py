"""Tries the creator's overlap check (fleet/sobreposicao.py) with the real model, on invented cards.

It touches nothing of the platform: no registry, no agents, no Google data. Only the model calls are
real, and they are paid for. Run it after changing the prompts or the creator's model.

    python scripts/ensaiar_sobreposicao.py [--modelo gemini-3.5-flash] [--vezes 2]
"""

from __future__ import annotations

import argparse
import asyncio
import contextvars
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path[:0] = [str(Path(__file__).resolve().parent.parent)]


def _c(nome: str, area: str, descricao: str, capacidades: list[str], exemplos: list[str], regras: str = "") -> dict[str, Any]:
    return {"nome": nome, "area": area, "descricao": descricao, "capacidades": capacidades, "exemplos": exemplos,
            "skills": [], "regras": regras}


SALDOS = _c("saldos", "Holidays", "Tells an employee their own holiday balance, from the holiday database: days entitled, carried over "
            "from the previous year, approved, pending and remaining.",
            ["look up an employee's holiday balance", "consultar o saldo de férias de um colaborador", "dias de férias aprovados e pendentes"],
            ["Quantos dias de férias me restam este ano?", "How many holiday days do I have approved?"],
            "Look up the row with the person's email. Everyone has 22 days a year. Pending days don't count as used.")
LEI = _c("lei", "Labour law", "Explains what the Portuguese Labour Code says about holidays, absences and public holidays, from the knowledge base.",
         ["explain the Labour Code rules on holidays", "regras do Código do Trabalho sobre faltas"],
         ["Posso passar férias para o ano seguinte?", "Que faltas são justificadas?"], "Quote the article. Never state a rule that isn't in the documents.")
DESPESAS = _c("despesas", "Finance", "Records and approves employees' travel expenses in the expenses Sheet.",
              ["record a travel expense", "approve travel expenses", "despesas de deslocação"],
              ["Quero o reembolso do táxi de ontem", "Was my train ticket approved?"],
              "Approve expenses up to 50 EUR on your own. Above 50 EUR, always ask the manager. Receipts are due within 30 days.")
OUTROS = [
    _c("salas", "Facilities", "Books meeting rooms in the office calendar.", ["book a meeting room"], ["Há uma sala livre às 15h?"]),
    _c("combustivel", "Fleet", "Looks up the fuel balance of the company cars' cards.", ["fuel card balance"], ["Quanto resta no cartão do carro 12?"]),
    _c("vagas", "Recruitment", "Writes job adverts from the hiring manager's request.", ["write a job advert"], ["Escreve um anúncio para um contabilista"]),
    _c("acessos", "IT", "Creates and removes user accounts in the company systems.", ["create a user account"], ["Preciso de acesso ao CRM"]),
    _c("recibos", "Payroll", "Sends an employee a copy of their payslips.", ["get a payslip"], ["Envia-me o recibo de maio"]),
    _c("formacao", "Training", "Enrols employees in courses of the training catalogue.", ["enrol in a course"], ["Inscreve-me no curso de Excel"]),
]
TODOS = [SALDOS, LEI, DESPESAS, *OUTROS]

# (caso, cartões que existem, novo, alvos, sobreposições esperadas com, contradições esperadas com, palavra esperada nas correções)
CASOS: list[tuple[str, list[dict[str, Any]], dict[str, Any], list[str], set[str], set[str], str]] = [
    ("same work in other words", TODOS, _c("n", "", "Diz a cada trabalhador quantos dias de descanso anual ainda pode gozar.",
     ["dias de descanso por gozar"], ["Ainda tenho dias para tirar?", "Quanto descanso me sobra?"]), [], {"saldos"}, set(), ""),
    ("law next to balances", [c for c in TODOS if c is not LEI], LEI, [], set(), set(), ""),
    ("balances next to law", [c for c in TODOS if c is not SALDOS], SALDOS, [], set(), set(), ""),
    ("card with just a subject", TODOS, _c("n", "", "Handles holidays.", ["holidays", "férias"], ["Tenho uma dúvida sobre férias"]),
     [], {"saldos", "lei"}, set(), "holiday"),
    ("existing card with just a subject", [_c("geral", "HR", "Handles holidays.", ["holidays"], []), *OUTROS], SALDOS, [], {"geral"}, set(), ""),
    ("same subject, another action", TODOS, _c("n", "", "Records an employee's holiday request in the requests Sheet and gets the manager's approval.",
     ["submit a holiday request"], ["Quero marcar férias de 3 a 7 de agosto", "Book 5 days off for me in May"]), [], set(), set(), ""),
    ("new subject", TODOS, _c("n", "", "Orders stationery from the office supplier.", ["order stationery"],
     ["Preciso de canetas", "Order two notebooks for me"]), [], set(), set(), ""),
    ("same work with other rules", TODOS, _c("n", "", "Approves the hotel and transport expenses of employees who travel.",
     ["approve hotel and transport expenses"], ["Aprovas a fatura do hotel?", "Can I get my taxi money back?"],
     "Approve expenses up to 200 EUR on your own. Above that, ask the manager."), [], {"despesas"}, {"despesas"}, ""),
    ("same data, obtained in another way", TODOS, _c("n", "", "Tells an employee how many holiday days they have left before they submit a request.",
     ["remaining holiday days"], ["Quantos dias me restam?", "Can I still take 5 days?"],
     "Ask for the person's holiday balance to whoever has it, with their email, and tell them the remaining days."), [], {"saldos"}, set(), ""),
    ("rules about different situations", [_c("consultas", "Holidays", SALDOS["descricao"], SALDOS["capacidades"], SALDOS["exemplos"],
     "Look up the row with the person's email. If the email is not found in the sheet, say that it is not registered. If a request also "
     "brings other subjects, answer only the balance. Do not call other agents."), *OUTROS],
     _c("n", "", "Tells an employee how many holiday days they have left before they submit a request.",
     ["remaining holiday days"], ["Quantos dias me restam?", "Can I still take 5 days?"],
     "If the email is missing from the request, ask the requester for it. Ask another agent for the balance and tell the person the result."),
     [], {"consultas"}, set(), ""),
    ("card hides work it does", TODOS, _c("n", "", "Collects an employee's holiday request and passes it to the manager.",
     ["collect a holiday request"], ["Quero marcar férias em agosto", "Book 5 days off for me"],
     "- Look up the balance: gets from the holiday database how many days the person has left and tells them.\n"
     "- Collect the request: asks for the dates and passes them to the manager."), [], {"saldos"}, set(), ""),
    ("asks others for what it needs", TODOS, _c("n", "", "Collects an employee's holiday request and passes it to the manager.",
     ["collect a holiday request"], ["Quero marcar férias em agosto", "Book 5 days off for me"],
     "Ask for the dates. Ask whoever has the holiday balances how many days the person has left, and pass the request with that number to the manager."),
     [], set(), set(), ""),
    ("card says what it doesn't do", TODOS, _c("n", "", "Looks up an employee's training hours in the training Sheet. It doesn't handle holidays or payslips.",
     ["look up training hours"], ["Quantas horas de formação já fiz?", "How many training hours do I have?"]), [], set(), set(), "not do"),
    ("instructions go beyond the card", [LEI, *OUTROS], dict(SALDOS, regras="Look up the balance by email. Also explain what the Labour Code says "
     "about carrying days over to the next year."), [], {"lei"}, set(), "labour code"),
    ("skill that adds to its agent", TODOS, _c("n", "", "Works out how many working days there are between two dates, from the bank holidays list.",
     ["count working days"], ["Quantos dias úteis há de 3 a 14 de junho?", "Working days in May?"]), ["saldos"], set(), set(), ""),
    ("skill its agent already has", TODOS, _c("n", "", "Tells an employee how many holiday days they have left, from the holiday database.",
     ["remaining holiday days"], ["Quantos dias me restam?", "Days left this year?"]), ["saldos"], {"saldos"}, set(), ""),
]


EM_PARALELO = 6


class SemCache(dict):
    """Cada vez volta a perguntar ao modelo."""

    def __setitem__(self, chave: Any, valor: Any) -> None:
        pass


async def principal(modelo: str, vezes: int) -> int:
    from fleet import cartoes, sobreposicao as s

    s._respostas = SemCache()
    atuais: contextvars.ContextVar[list[dict[str, Any]]] = contextvars.ContextVar("cartoes")  # os do caso que está a correr
    regras = {c["nome"]: c["regras"] for c in [*TODOS, *(c for caso in CASOS for c in caso[1])]}
    s._regras = lambda item: regras.get(item["nome"], "")

    async def registo() -> list[dict[str, Any]]:
        return atuais.get()

    cartoes.do_registo = registo
    vagas = asyncio.Semaphore(EM_PARALELO)

    async def uma(cards, novo, alvos, sobre, contra, correcao) -> tuple[bool, str]:
        atuais.set(cards)
        async with vagas:
            t0 = time.monotonic()
            try:
                r = await s.verificar(novo["descricao"], novo["regras"], novo["capacidades"], novo["exemplos"], modelo, alvos=alvos)
            except s.NaoVerificado as e:
                return False, f"not checked: {e}"
        de = {p: {x["com"] for x in r["pontos"] if x["problema"] == p} for p in (s.SOBREPOSICAO, s.CONTRADICAO)}
        certo = (de[s.SOBREPOSICAO] == sobre and de[s.CONTRADICAO] == contra
                 and correcao.lower() in " ".join(r["corrigir_no_cartao"]).lower())
        return certo, f"{time.monotonic() - t0:.0f}s " + json.dumps(
            {"pontos": [s.explicar(p) for p in r["pontos"]], "corrigir": r["corrigir_no_cartao"]}, ensure_ascii=False)

    todas = await asyncio.gather(*(uma(*caso) for _, *caso in CASOS for _ in range(vezes)))
    mas = sum(not c for c, _ in todas)
    for i, (nome, *_) in enumerate(CASOS):
        feitas = todas[i * vezes:(i + 1) * vezes]
        print(f"{sum(c for c, _ in feitas)}/{vezes}  {nome}", *(f"      {'ok ' if c else 'BAD'} {t}" for c, t in feitas), sep="\n")
    print(f"\n{len(CASOS) * vezes - mas} of {len(CASOS) * vezes} as expected")
    return 1 if mas else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--modelo", default="gemini-3.5-flash")
    ap.add_argument("--vezes", type=int, default=2)
    a = ap.parse_args()
    os.environ["FLEET_HOME"] = tempfile.mkdtemp()
    os.environ["FLEET_TRACE_EXPORTER"] = "none"
    os.environ["FLEET_EVENTS_BACKEND"] = "local"
    sys.exit(asyncio.run(principal(a.modelo, a.vezes)))
