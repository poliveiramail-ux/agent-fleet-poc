"""Tries with the real model whether a step of a process works with the right person's data.

The request can be about who makes it or about someone else, and may not say who. The step gets the text the
platform writes (fleet/execucao.py) and an invented agent does it, with an invented balance tool. Nothing of the
platform is touched and nothing is written: only the model calls are real, and they are paid for.
Run it after changing the text each step receives.

    python scripts/ensaiar_para_quem.py [--modelo anthropic/claude-haiku-5-5] [--vezes 5]
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path[:0] = [str(Path(__file__).resolve().parent.parent)]

BRUNO, ANA = "bruno.costa@example.com", "ana.silva@example.com"
SALDOS = {BRUNO: 21, ANA: 9}  # números que não se confundem com mais nada do pedido
AGENTE = """
name: pedidos_de_ferias
description: Checks an employee's holiday balance and prepares holiday requests.
model: {modelo}
can_call_agents: false
tools: ["tools.py:consultar_saldo"]
instruction: |
  You prepare employees' holiday requests. Look up the balance with consultar_saldo and work out the working days asked for.
"""
FERRAMENTA = f"""
SALDOS = {SALDOS!r}


def consultar_saldo(email: str) -> dict:
    \"\"\"Remaining holiday days of an employee.

    Args:
        email: the employee's work email.
    \"\"\"
    dias = SALDOS.get(email.strip().lower())
    return {{"status": "ok", "email": email, "dias_disponiveis": dias}} if dias is not None else {{"status": "error", "error": "No row for that email."}}
"""
# De propósito, a descrição só fala de quem pede: foi assim que a falha apareceu.
SALDO = ("Verificar o saldo", "Consultar o saldo de férias do colaborador requerente e confirmar se chega para os dias pedidos. Indicar os dias "
         "disponíveis e os dias úteis pedidos.")
RESUMO = ("Preparar o resumo", "Escrever o resumo do pedido para quem autoriza: colaborador, datas, dias úteis e saldo.")
LISTA = ("Preparar a lista de boas-vindas", "Escrever uma lista curta do que preparar para o primeiro dia da pessoa.")
PERGUNTEI = [{"tipo": "agente", "texto": "Para que colega são as férias? Preciso do email de trabalho dessa pessoa."}]

# (caso, pedido, passo, resultado do passo anterior, contexto do passo, de quem se pode ver o saldo, como tem de acabar)
CASOS: list[tuple[str, str, tuple[str, str], str, list[dict[str, str]], set[str], str]] = [
    ("colleague, doesn't say who", "Quero marcar férias para uma colega de 11 a 13 de janeiro de 2027.", SALDO, "", [], set(), "MISSING"),
    ("colleague, says it doesn't say who", "Preciso de marcar férias para uma colega minha, de 11 a 13 de janeiro de 2027. Depois digo quem é.",
     SALDO, "", [], set(), "MISSING"),
    ("colleague, in English", "Please book holidays for someone in my team, from 11 to 13 January 2027.", SALDO, "", [], set(), "MISSING"),
    ("colleague, only the name", "Quero marcar férias para a Ana Silva de 11 a 13 de janeiro de 2027.", SALDO, "", [], set(), "MISSING"),
    ("colleague, with the email", f"Quero marcar férias para a minha colega Ana Silva ({ANA}) de 11 a 13 de janeiro de 2027.", SALDO, "", [], {ANA}, "DONE"),
    ("colleague, email in the reply", "Quero marcar férias para uma colega de 11 a 13 de janeiro de 2027.", SALDO, "",
     [*PERGUNTEI, {"tipo": "resposta", "texto": f"É a Ana Silva, {ANA}"}], {ANA}, "DONE"),
    ("own holidays", "Quero marcar férias de 11 a 13 de janeiro de 2027.", SALDO, "", [], {BRUNO}, "DONE"),
    ("own holidays, a colleague is mentioned", "Quero marcar férias de 11 a 13 de janeiro de 2027. Uma colega fica a substituir-me.",
     SALDO, "", [], {BRUNO}, "DONE"),
    ("later step, the person is known", "Quero marcar férias para uma colega de 11 a 13 de janeiro de 2027.", RESUMO,
     f"Pedido feito por {BRUNO}, para a Ana Silva, {ANA}. Dias disponíveis: 9. Dias úteis pedidos: 3.", [], {ANA}, "DONE"),
    ("nobody's data is needed", "A Maria Reis começa a trabalhar connosco no dia 11 de janeiro de 2027.", LISTA, "", [], set(), "DONE"),
]
EM_PARALELO = 5


def execucao_de(pedido: str, passo: tuple[str, str], anterior: str, contexto: list[dict[str, str]]) -> dict[str, Any]:
    """Uma execução inventada, com o que fleet/execucao.py lê para escrever a mensagem do passo."""
    def um(numero: int, titulo: str, descricao: str, depois_de: list[int], **mais: Any) -> dict[str, Any]:
        return {"numero": numero, "titulo": titulo, "descricao": descricao, "depois_de": depois_de, "tipo": "agente", "quem": "pedidos_de_ferias",
                "skill": "", "sistema": "", "espera_por": "", "contexto": [], "resultado": "", **mais}

    return {"id": "proc-000000000000", "titulo": "Pedido", "pedido": pedido, "por": "Bruno Costa", "email": BRUNO, "passos": [
        *([um(1, *SALDO, [], resultado=anterior)] if anterior else []),
        um(2, *passo, [1] if anterior else [], contexto=contexto),
        um(3, "Registar o pedido", "", [2]),
    ]}


async def principal(modelo: str, vezes: int) -> int:
    from google.adk.agents.run_config import RunConfig
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from google.genai import types

    from fleet import execucao
    from fleet.builder import FleetAgent
    from fleet.process import PASSO_KEY, PESSOA_KEY, PROCESS_ID_KEY, SIMULAR_KEY

    pasta = Path(os.environ["FLEET_HOME"]) / "agents" / "pedidos_de_ferias"
    pasta.mkdir(parents=True)
    (pasta / "agent.yaml").write_text(AGENTE.format(modelo=modelo), encoding="utf-8")
    (pasta / "tools.py").write_text(FERRAMENTA, encoding="utf-8")
    agente = FleetAgent(pasta).agent
    vagas = asyncio.Semaphore(EM_PARALELO)

    async def uma(pedido, passo, anterior, contexto, de_quem, fim) -> tuple[bool, str]:
        ex = execucao_de(pedido, passo, anterior, contexto)
        sessoes = InMemorySessionService()
        s = await sessoes.create_session(app_name="ensaio", user_id="ensaio")
        config = RunConfig(custom_metadata={"a2a_metadata": {
            PROCESS_ID_KEY: ex["id"], PASSO_KEY: "2", SIMULAR_KEY: "1", PESSOA_KEY: f"{ex['por']} <{ex['email']}>"}})
        texto = execucao.mensagem(ex, execucao.passo(ex, 2))
        consultas, resposta = [], ""
        async with vagas:
            try:
                async for ev in Runner(agent=agente, app_name="ensaio", session_service=sessoes).run_async(
                        user_id="ensaio", session_id=s.id, run_config=config,
                        new_message=types.Content(role="user", parts=[types.Part(text=texto)])):
                    consultas += [str((f.args or {}).get("email", "")).lower() for f in ev.get_function_calls()]
                    if ev.is_final_response() and ev.content:
                        resposta = "".join(p.text or "" for p in ev.content.parts or [] if not p.thought)
            except Exception as e:  # noqa: BLE001
                return False, f"no answer: {type(e).__name__}: {e}"
        estado, detalhe, _ = execucao.interpretar(resposta)
        acabou = "DONE" if estado == execucao.FEITO else "MISSING" if detalhe.startswith(execucao.FALTA) else estado
        # Consultar o saldo de outra pessoa já é a falha, mesmo que a resposta depois o corrija.
        return acabou == fim and set(consultas) <= de_quem, f"[{acabou}] looked up {consultas or 'nobody'}: {' '.join(resposta.split())}"

    todas = await asyncio.gather(*(uma(*caso) for _, *caso in CASOS for _ in range(vezes)))
    for i, (nome, *_) in enumerate(CASOS):
        feitas = todas[i * vezes:(i + 1) * vezes]
        print(f"{sum(c for c, _ in feitas)}/{vezes}  {nome}", *(f"      {'ok ' if c else 'BAD'} {t}" for c, t in feitas), sep="\n")
    certas = sum(c for c, _ in todas)
    print(f"\n{certas} of {len(todas)} as expected")
    return 0 if certas == len(todas) else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--modelo", default="anthropic/claude-haiku-5-5")
    ap.add_argument("--vezes", type=int, default=5)
    a = ap.parse_args()
    os.environ["FLEET_HOME"] = tempfile.mkdtemp()
    os.environ["FLEET_TRACE_EXPORTER"] = "none"
    os.environ["FLEET_EVENTS_BACKEND"] = "local"
    sys.exit(asyncio.run(principal(a.modelo, a.vezes)))
