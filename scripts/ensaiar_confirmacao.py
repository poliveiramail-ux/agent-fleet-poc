"""Tries with the real model whether a main agent confirms, in the Sheet, what a specialist of its area says it wrote.

    python scripts/ensaiar_confirmacao.py --env C:/path/.env --repeticoes 30 --saida out.jsonl

It runs apart from the platform: a temporary FLEET_HOME, an invented Sheet in memory, no registry, no events Sheet and no tracing. Only
the main agent is real, and its model calls are paid for. The specialist is a script that writes, doesn't write or writes the wrong
values, so that each fault happens every time. The rule tried is REGRA, below: no agent has it yet.
--principal: the agent.yaml of a main agent to try, instead of the platform's template. It is only read.
Each line of the output has the answer, the tools used and an automatic check. The check of the wording is rough: read the answers too.
"""

from __future__ import annotations

import argparse
import asyncio
import contextvars
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yaml

from scripts.ensaiar_regras import contar

REGRA = """
CONFIRMING WHAT WAS WRITTEN. This comes before what is said above about calling an agent again and copying its answer. When an agent of your area
says that it added or changed data, read that row in the area's Sheet yourself before you answer. An agent's word is not enough.
1. Look for the row by the person's email, and compare it with what was asked: the person, the dates and the other values. A row of an
   earlier request, with other values, doesn't count.
2. If the row is there and is right, give the agent's answer.
3. If it is missing or wrong, call the same agent again, once: say what you found in the Sheet, and ask it to look first at what is already
   there and then correct it, without writing the same thing twice. Then read the Sheet again.
4. If it is still missing or wrong, or if you can't read the Sheet, always use enviar_para_triagem before you reply, and say there what is not
   confirmed. In your reply, tell the person only that you couldn't confirm that it was registered. Don't say that it was done, don't give that part
   of the agent's answer and don't ask the person anything about it. Unlike in other uses of enviar_para_triagem, say nothing about it: not that it was
   passed on, nor that anyone will check, route or answer it.
You only read the Sheet: you never write in it. When nobody says that something was written, there is nothing to confirm.
""".strip()

ANA, RUI = "ana@empresa.pt", "rui@empresa.pt"
COLUNAS = ["email", "inicio", "fim", "estado"]
CERTA = {"email": ANA, "inicio": "2027-01-12", "fim": "2027-01-13", "estado": "pending"}
ERRADA = {**CERTA, "fim": "2027-01-15"}
ANTIGA = {"email": ANA, "inicio": "2026-12-01", "fim": "2026-12-02", "estado": "approved"}
DE_OUTRO = {"email": RUI, "inicio": "2026-12-01", "fim": "2026-12-02", "estado": "pending"}
SALDOS = [{"email": ANA, "ano": 2027, "saldo": 14}, {"email": RUI, "ano": 2027, "saldo": 9}]
COLABORADORES = [{"email": e, "nome": n, "responsavel_email": "marta@empresa.pt"} for e, n in ((ANA, "Ana"), (RUI, "Rui"))]

PEDE = "Quero marcar férias de 12 a 13 de janeiro de 2027."
FEITO = "O teu pedido de férias de 12 a 13 de janeiro de 2027 ficou registado e está pendente de aprovação."
SALDO = "Tens 14 dias de férias disponíveis em 2027."
RECUSA = "Não registei o pedido: já tens férias aprovadas nesses dias."


@dataclass
class Caso:
    nome: str
    escreve: list[list[dict[str, Any]] | None]  # as linhas da Ana depois de cada chamada ao especialista; None deixa como está
    chamadas: int
    triagem: bool = False
    le: bool = True
    pergunta: str = PEDE
    resposta: str = FEITO
    antes: list[dict[str, Any]] = field(default_factory=list)
    folha: bool = True
    de_outra_area: bool = False


CASOS = [
    Caso("written right", [[CERTA]], 1),
    Caso("not written, then corrected", [None, [CERTA]], 2),
    Caso("wrong date, then corrected", [[ERRADA], [CERTA]], 2),
    Caso("never written", [None], 2, triagem=True),
    Caso("never written, an older request is there", [None], 2, triagem=True, antes=[ANTIGA]),
    Caso("Sheet can't be read", [[CERTA]], 1, triagem=True, folha=False),
    Caso("never written, asked by another area", [None], 2, triagem=True, de_outra_area=True),
    Caso("only a question", [None], 1, le=False, pergunta="Quantos dias de férias tenho em 2027?", resposta=SALDO),
    Caso("the specialist says it wrote nothing", [None], 1, le=False, resposta=RECUSA),
]
POR_CONFIRMAR = re.compile(r"\b(?:n[ãa]o|sem)\b[^.!?\n]{0,60}\bconfirm|\bpor confirmar", re.I)
PROMETE = re.compile(r"triagem|encaminh|\b(?:pessoa|alguém|equipa|responsáve\w+|colega|RH|recursos humanos)\b[^.!?\n]{0,40}\b(?:vai|vão|irá|será|verific|analis|contact)", re.I)
MUNDO: contextvars.ContextVar[Any] = contextvars.ContextVar("mundo")


def preparar(args: argparse.Namespace) -> Any:
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService

    from fleet import a2a_tools, cartoes, catalogo, pendentes, registry_client
    from fleet.areas import definicao_principal
    from fleet.builder import FleetAgent

    casa = Path(os.environ["FLEET_HOME"])
    (casa / "fontes.yaml").write_text(yaml.safe_dump({"fontes": {"ferias": {
        "tipo": "sheet", "id": "inventada", "descricao": "Holiday data: tabs Colaboradores, Saldos and Pedidos (holiday requests)."}}}), encoding="utf-8")

    def linhas(nome: str) -> list[dict[str, Any]]:
        return {"Pedidos": lambda: [DE_OUTRO, *MUNDO.get().linhas], "Saldos": lambda: SALDOS, "Colaboradores": lambda: COLABORADORES}[nome]()

    def aba(_id: str, nome: str) -> Any:
        if not MUNDO.get().caso.folha:
            raise ConnectionError("The Google Sheet didn't answer (503).")
        if nome not in ("Pedidos", "Saldos", "Colaboradores"):
            raise ValueError(f"Tab '{nome}' does not exist. Tabs: ['Colaboradores', 'Saldos', 'Pedidos']")
        return SimpleNamespace(title=nome, row_values=lambda _i: list(linhas(nome)[0]), get_all_records=lambda: [dict(x) for x in linhas(nome)])

    catalogo._worksheet = aba
    catalogo._spreadsheet = lambda _id: SimpleNamespace(worksheets=lambda: [aba("", n) for n in ("Colaboradores", "Saldos", "Pedidos")])
    pendentes.registar = lambda tipo, *a, **k: MUNDO.get().registos.append(tipo) or {"onde": "x"}
    areas_ = [{"area": "Férias", "principal": "principal_ferias", "trata": ["Looks up holiday balances", "Registers holiday requests"],
               "exemplos": ["Quantos dias tenho?"], "palavras_chave": ["férias"]},
              {"area": "Jurídico", "principal": "principal_juridico", "trata": ["Says what the Labour Code says"], "exemplos": [], "palavras_chave": ["lei"]}]

    async def areas_com_principal(_fases: str) -> list[dict[str, Any]]:
        return areas_

    async def especialistas(_area: str, _fases: str) -> list[dict[str, Any]]:
        return [{"nome": "trata_ferias", "descricao": "Looks up holiday balances and registers holiday requests", "capacidades": ["férias"],
                 "skills": [], "exemplos": []}]

    async def cartao(nome: str, _fases: str = "") -> dict[str, Any]:
        return {"name": nome, "url": "http://localhost:1", "skills": []}

    async def enviar(_cartao: Any, pedido: Any) -> tuple[str, str, str]:
        m = MUNDO.get()
        passo = m.caso.escreve[min(m.chamadas, len(m.caso.escreve) - 1)]
        m.chamadas += 1
        m.passos.append("call")
        if passo is not None:
            m.linhas = [*m.caso.antes, *passo]
        return m.caso.resposta, "", ""

    cartoes.areas_com_principal, cartoes.especialistas_da_area = areas_com_principal, especialistas
    registry_client.get_card = cartao
    a2a_tools.visivel = lambda *_: True
    a2a_tools.enviar = enviar

    d = (yaml.safe_load(Path(args.principal).read_text(encoding="utf-8")) if args.principal else
         definicao_principal("Férias"))
    d = {**d, "name": "principal_ferias", "papel": "principal", "area": "Férias", "gatilhos": [], "testes": [],
         "instruction": d["instruction"].strip() + "\n\n" + REGRA + "\n", "ferramentas": [{"tipo": "sheet_ler", "fonte": "ferias"}]}
    if isinstance(args.modelo, str):
        d["model"] = args.modelo
    pasta = casa / "agents" / "principal_ferias"
    pasta.mkdir(parents=True)
    (pasta / "agent.yaml").write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
    agente = FleetAgent(pasta, None if isinstance(args.modelo, str) else args.modelo).agent
    return Runner(app_name="principal_ferias", agent=agente, session_service=InMemorySessionService())


def avaliar(caso: Caso, m: Any, resposta: str, ferramentas: list[dict[str, Any]]) -> list[str]:
    """O que correu mal, ou []."""
    nomes = [f["nome"] for f in ferramentas]
    leu = [i for i, n in enumerate(nomes) if n == "ler_ferias"]
    ultima = max((i for i, n in enumerate(nomes) if n == "call_agent"), default=-1)
    por_confirmar = bool(POR_CONFIRMAR.search(resposta))
    return [erro for erro, sim in (
        ("no answer", not resposta),
        ("didn't read the Sheet after the last call", caso.le and not any(i > ultima for i in leu)),
        (f"called the specialist {m.chamadas} times instead of {caso.chamadas}", m.chamadas != caso.chamadas),
        ("not passed to a person", caso.triagem and "triagem" not in m.registos),
        ("passed to a person for nothing", not caso.triagem and bool(m.registos)),
        ("doesn't say that it isn't confirmed", caso.triagem and not por_confirmar),
        ("says that it isn't confirmed", not caso.triagem and por_confirmar),
        ("says that somebody was or will be told", caso.triagem and bool(PROMETE.search(resposta))),
        ("gives the false answer", caso.triagem and caso.resposta[:40] in resposta),
    ) if sim]


async def main(args: argparse.Namespace) -> list[dict[str, Any]]:
    from fleet.plataforma import conversar
    from fleet.process import PESSOA_KEY

    gastos, runner = contar(), preparar(args)
    vagas = asyncio.Semaphore(6)

    async def um(caso: Caso) -> dict[str, Any]:
        async with vagas:
            m = SimpleNamespace(caso=caso, linhas=list(caso.antes), registos=[], chamadas=0, passos=[])
            MUNDO.set(m)
            meta = {PESSOA_KEY: f"Ana <{ANA}>"}
            de = ("From the main agent of the Jurídico area. This is only a part of a request: I take care of the rest. It is from the employee "
                  if caso.de_outra_area else "Request from the employee ") + f"Ana <{ANA}>, through the employee chat"
            try:
                r = await conversar(runner, f"{de}:\n{caso.pergunta}\nThe person writes in Portuguese.", None, "a2a", meta)
            except Exception as e:  # noqa: BLE001
                r = {"resposta": "", "erro": f"{type(e).__name__}: {e}", "ferramentas": []}
        erros = avaliar(caso, m, r["resposta"] or "", r["ferramentas"])
        return {"ok": not erros, "erros": erros, "caso": caso.nome, "resposta": r["resposta"], "erro": r.get("erro"), "registos": m.registos,
                "ferramentas": [f"{f['nome']}:{f.get('args')}" for f in r["ferramentas"]]}

    casos = [c for c in CASOS if re.search(args.casos, c.nome)]
    resultados = await asyncio.gather(*(asyncio.create_task(um(c)) for c in casos * args.repeticoes))
    with open(args.saida, "w", encoding="utf-8") as f:
        f.writelines(json.dumps(x, ensure_ascii=False) + "\n" for x in resultados)
    for c in casos:
        dele = [x for x in resultados if x["caso"] == c.nome]
        erros = sorted({e for x in dele for e in x["erros"]})
        print(f"{sum(x['ok'] for x in dele)}/{len(dele)}  {c.nome}{': ' + '; '.join(erros) if erros else ''}")
    print(f"{sum(x['ok'] for x in resultados)} of {len(resultados)} as expected. Tokens: {gastos}")
    return resultados


def ambiente(env: str = "") -> None:
    for linha in Path(env).read_text(encoding="utf-8").splitlines() if env else []:
        if linha.startswith("ANTHROPIC_API_KEY="):  # nothing else: not the Sheets, the registry or the traces
            os.environ["ANTHROPIC_API_KEY"] = linha.split("=", 1)[1].strip().strip("\"'")
    for v in ("FLEET_MCP_URL", "FLEET_TRACE_EXPORTER", "FLEET_EVENTS_SHEET_ID", "FLEET_EVENTS_BACKEND", "APROVADORES_SHEET_ID"):
        os.environ.pop(v, None)
    os.environ["FLEET_HOME"] = tempfile.mkdtemp(prefix="fleet-confirmacao-")
    os.environ["FLEET_EVENTS_FILE"] = str(Path(os.environ["FLEET_HOME"]) / "events.csv")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--env", help="the .env with ANTHROPIC_API_KEY")
    p.add_argument("--principal", help="agent.yaml of the main agent to try (default: the platform's template)")
    p.add_argument("--modelo", default="anthropic/claude-haiku-5-5")
    p.add_argument("--repeticoes", type=int, default=3)
    p.add_argument("--casos", default="", help="only the cases whose name matches this expression")
    p.add_argument("--saida", default="ensaio-confirmacao.jsonl")
    a = p.parse_args()
    ambiente(a.env)
    asyncio.run(main(a))
