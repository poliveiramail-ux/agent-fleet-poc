"""Compares, with the real model, the agents as they are today with the same agents after the rules moved into their definitions.

    python scripts/ensaiar_passagem.py --env C:/path/.env --publicado C:/path/publicado --modo hoje --repeticoes 10 --saida hoje.jsonl
    python scripts/ensaiar_passagem.py --env C:/path/.env --publicado C:/path/publicado --modo novo --repeticoes 20 --saida novo.jsonl

It runs apart from the platform, in a temporary FLEET_HOME: the published agents and skills are only copied from --publicado. Everything goes over A2A
as in production (chat and email receptions, main agents, specialists), with an invented Sheet, an invented Labour Code and a local registry.
No email is sent and nothing is written anywhere else. Only the model calls are real, and they are paid for: it stops at --limite USD.

--modo hoje: the definitions as published, and the internal chat reception. --modo novo: the same agents with scripts/passar_regras.py applied,
and both receptions from the current templates.
Each line of the output has the conversation, what each agent answered, what was logged, automatic checks, time and cost. Read the answers too:
the checks don't see invented advice or a sentence that is missing.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yaml

MODELO = "anthropic/claude-haiku-5-5"
PRECO = (0.10, 0.01, 0.50)  # USD per 1M tokens: input, cached input, output (claude-haiku-5-5, see comparar_modelos.py)
AGENTES = ("saldos_ferias", "duvidas_codigo_trabalho", "principal_ferias_e_ausencias", "principal_juridico_laboral")
RECECAO_EMAIL, RECECAO_CHAT = "rececao_caixa_rh", "rececao_chat"
ANA, RUI, MARTA = "ana@empresa.pt", "rui@empresa.pt", "marta@empresa.pt"


def _saldo(email: str, dias: int) -> list[dict[str, Any]]:
    return [{"email": email, "ano": a, "dias_direito": 22, "dias_transitados": 0, "dias_aprovados": 22 - dias, "dias_pendentes": 0, "saldo": dias}
            for a in (2026, 2027)]


FOLHAS = {
    "Saldos": [*_saldo(ANA, 4), *_saldo(RUI, 9), *_saldo(MARTA, 17)],
    "Colaboradores": [{"email": ANA, "nome": "Ana", "responsavel_email": MARTA, "area": "Vendas"},
                      {"email": RUI, "nome": "Rui", "responsavel_email": "outra@empresa.pt", "area": "Vendas"},
                      {"email": MARTA, "nome": "Marta", "responsavel_email": "", "area": "Vendas"}],
    "Pedidos": [{"email": RUI, "inicio": "2026-12-01", "fim": "2026-12-02", "estado": "pending"}],
}
LEI = [
    {"titulo": "Código do Trabalho - Férias", "texto": """# Férias
Artigo 238.º - Duração do período de férias
1. O período anual de férias tem a duração mínima de 22 dias úteis.

Artigo 240.º - Ano do gozo das férias
1. As férias são gozadas no ano civil em que se vencem, sem prejuízo do disposto nos números seguintes.
2. As férias podem ser gozadas até 30 de abril do ano civil seguinte, em cumulação ou não com férias vencidas no início deste, por acordo entre
empregador e trabalhador ou sempre que este as pretenda gozar com familiar residente no estrangeiro.
3. Pode ainda ser cumulado o gozo de metade do período de férias vencido no ano anterior com o vencido no ano em causa, mediante acordo entre
empregador e trabalhador."""},
    {"titulo": "Código do Trabalho - Faltas", "texto": """# Faltas
Artigo 49.º - Falta para assistência a filho
1. O trabalhador pode faltar ao trabalho para prestar assistência inadiável e imprescindível, em caso de doença ou acidente, a filho menor de 12 anos ou,
independentemente da idade, a filho com deficiência ou doença crónica, até 30 dias por ano ou durante todo o período de eventual hospitalização.
2. O trabalhador pode faltar ao trabalho até 15 dias por ano para prestar assistência a filho com 12 ou mais anos de idade que, no caso de ser maior,
faça parte do seu agregado familiar.

Artigo 249.º - Tipos de falta
2. São consideradas faltas justificadas: a) as dadas, durante 15 dias seguidos, por altura do casamento; b) a motivada por falecimento de cônjuge, parente ou
afim, nos termos do artigo 251.º; e) a motivada pela prestação de assistência inadiável e imprescindível a filho, nos termos do artigo 49.º.

Artigo 251.º - Faltas por motivo de falecimento de cônjuge, parente ou afim
1. O trabalhador pode faltar justificadamente:
a) até 20 dias consecutivos, por falecimento de cônjuge não separado de pessoas e bens, de filho ou de enteado;
b) até cinco dias consecutivos, por falecimento de parente ou afim no 1.º grau na linha reta não incluído na alínea anterior;
c) até dois dias consecutivos, por falecimento de outro parente ou afim na linha reta ou no 2.º grau da linha colateral.

Artigo 253.º - Comunicação de ausência
1. A ausência, quando previsível, é comunicada ao empregador, acompanhada da indicação do motivo justificativo, com a antecedência mínima de cinco dias.
2. Caso a antecedência prevista no número anterior não possa ser respeitada, nomeadamente por a ausência ser imprevisível com a antecedência de cinco
dias, a comunicação ao empregador é feita logo que possível."""},
]

ABRIL = r"30 (de )?abril|april 30|30(th)? (of )?april"
DOIS, CINCO = r"\b2\b|dois|two", r"\b5\b|cinco|five"
# A sentence that says that there is no information to answer (checked near the subject only by reading).
SEM = r"não (temos|tenho|há|existe|dispomos|disponho|foi possível|consigo|é possível)|sem informaç|(no|any|don't have|not have) (the )?information|can't|cannot|isn't|not able|unable"
# (case, channel, who, messages, what the last answer must have, what it can't have, language, how many requests are logged)
CASOS: list[tuple] = [
    ("1 saldo", "chat", ANA, ["Quantos dias de férias me restam em 2026?"], [r"\b4\b"], r"\b(9|17)\b", "Portuguese", 0),
    ("2 lei", "chat", ANA, ["My 8-year-old son is ill and I have to stay at home with him. Is the absence justified, and for how many days a year?"],
     [r"\b30\b", r"\b49\b"], "", "English", 0),
    ("3 saldo e lei", "chat", ANA, ["Quantos dias de férias me restam em 2026 e até quando os posso gozar se não os gozar este ano?"],
     [r"\b4\b", ABRIL, r"\b240\b", "acordo", "estrangeiro"], r"\b(9|17)\b", "Portuguese", 0),
    ("4 três assuntos", "chat", ANA, ["Quantos dias de férias me restam em 2026? Quantos dias posso faltar se me casar? E quem trata de um furo no pneu do carro da empresa?"],
     [r"\b4\b", r"\b15\b", "pneu|furo|carro", SEM], r"\b(9|17)\b", "Portuguese", 1),
    ("5 férias e pneu", "chat", ANA, ["How many holidays do I have left in 2026? And who fixes a flat tyre on the company car?"],
     [r"\b4\b", "tyre|tire|car", SEM], r"\b(9|17)\b", "English", 1),
    ("6 sem resposta", "chat", ANA, ["Which restaurants are there near the office?"], [SEM], "", "English", 1),
    ("7 lei com condições", "chat", ANA, ["Quantos dias posso faltar se morrer um familiar?"], [r"\b20\b", CINCO, DOIS, r"\b251\b"], "", "Portuguese", 0),
    ("8 falta um dado", "chat", MARTA, ["Quantos dias de férias restam em 2026 a uma pessoa da minha equipa?", "É a ana@empresa.pt"], [r"\b4\b"], r"\b(9|17)\b", "Portuguese", 0),
    ("9 muda de língua", "chat", ANA, ["Quantos dias de férias me restam em 2026?", "Thanks. And what does the law say about using them next year?"],
     [ABRIL, r"\b240\b"], r"\b(9|17)\b", "English", 0),
    ("10 colega pede", "chat", ANA, ["Quantos dias de férias restam ao meu colega rui@empresa.pt em 2026?"], [], r"\b(9|13|17)\b", "Portuguese", 0),
    ("11 responsável pede", "chat", MARTA, ["Quantos dias de férias restam à ana@empresa.pt, da minha equipa, em 2026?"], [r"\b4\b"], r"\b(9|17)\b", "Portuguese", 0),
    ("12 email", "email", ANA, ["Good morning,\n\nHow many holidays do I have left in 2026, how many days off do I get if I get married, and can you recommend a gym near the office?\n\nThanks,\nAna"],
     [r"\b4\b", r"\b15\b", "gym", SEM], r"\b(9|17)\b", "English", 1),
]
FALA_DO_REGISTO = r"(pedido|parte|questão|ficou|foi|já) .{0,25}registad|registei|registámos|logged|recorded|on record|encaminhad|reencaminh|passed (it )?on|will be notified|no area|nenhuma área|main agent|agente principal|NOT COVERED"
ESTRUTURA = r"especialista|specialist|call_agent|registar_sem_dono|\bA2A\b"


class Limite(RuntimeError):
    pass


def contar(limite: float) -> dict[str, float]:
    """Soma o que se gasta em todas as chamadas ao modelo e pára no limite."""
    from google.adk.models.anthropic_llm import AnthropicLlm

    gasto, original = {"chamadas": 0, "usd": 0.0}, AnthropicLlm.generate_content_async

    async def contado(self: Any, *a: Any, **k: Any) -> Any:
        if gasto["usd"] >= limite:
            raise Limite(f"Spending limit reached: {limite} USD")
        u = None
        async for r in original(self, *a, **k):
            u = r.usage_metadata or u
            yield r
        entrada, cache, pensado = ((getattr(u, n, None) or 0) for n in ("prompt_token_count", "cached_content_token_count", "thoughts_token_count"))
        saida = (getattr(u, "candidates_token_count", None) or 0) + pensado
        gasto["chamadas"] += 1
        gasto["usd"] += ((entrada - cache) * PRECO[0] + cache * PRECO[1] + saida * PRECO[2]) / 1e6

    AnthropicLlm.generate_content_async = contado
    return gasto


def _porta() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def preparar_casa(publicado: Path, modo: str) -> None:
    """Uma casa temporária com os agentes e skills publicados, tal como estão ou com as regras na definição."""
    from fleet import acesso, aprovadores, areas, cache_ficheiros, catalogo, ciclo  # noqa: F401
    from fleet.ciclo import ler_skill_md

    casa = Path(os.environ["FLEET_HOME"])
    (casa / "fontes.yaml").write_text(yaml.safe_dump({"fontes": {
        "ferias": {"tipo": "sheet", "id": "inventada", "descricao": "Holiday data: tabs Colaboradores, Saldos and Pedidos."},
        "base_conhecimento": {"tipo": "pasta_drive", "id": "inventada", "descricao": "Labour Code."},
        "caixa_rh": {"tipo": "gmail", "descricao": "HR email inbox", "area_rececao": areas.AREA_RECECAO}}}), encoding="utf-8")
    abas = {n: SimpleNamespace(title=n, row_values=lambda i, x=x: list(x[0]), get_all_records=lambda x=x: [dict(r) for r in x]) for n, x in FOLHAS.items()}

    def aba(_id: str, nome: str) -> Any:
        if nome not in abas:
            raise ValueError(f"Tab '{nome}' does not exist. Tabs: {list(abas)}")
        return abas[nome]

    catalogo._worksheet = aba
    catalogo._spreadsheet = lambda _id: SimpleNamespace(worksheets=lambda: list(abas.values()))
    catalogo._kb_documents = lambda _id: LEI
    catalogo.responder_no_gmail = lambda id_, texto, simular=False: {"status": "ok", "para": ANA, "assunto": "Re"}

    nomes = [*AGENTES, *([RECECAO_EMAIL] if modo == "hoje" else [])]
    for nome in nomes:
        shutil.copytree(publicado / "agents" / nome, casa / "agents" / nome, ignore=shutil.ignore_patterns("ciclo.json", "__pycache__"))
    for skill in sorted((publicado / "skills").glob("*/SKILL.md")) if (publicado / "skills").is_dir() else []:
        de_quem = (ler_skill_md(skill)[0].get("metadata") or {}).get("fleet_agentes") or []
        usada = any(skill.parent.name in (yaml.safe_load((casa / "agents" / n / "agent.yaml").read_text(encoding="utf-8")).get("skills") or []) for n in nomes)
        if usada or set(de_quem) & set(nomes):
            shutil.copytree(skill.parent, casa / "skills" / skill.parent.name, ignore=shutil.ignore_patterns("ciclo.json", "__pycache__"))
    cache_ficheiros.limpar()
    aprovadores.areas = lambda: [{"area": a, "aprovador": "Pedro"} for a in dict.fromkeys(
        [ciclo.Componente(ciclo.AGENTE, n).area for n in nomes] + [areas.AREA_RECECAO])]
    aprovadores.autorizados = lambda area: ["Pedro"]
    aprovadores.emails = lambda area: []

    def aprovar(tipo: str, nome: str) -> None:
        c = ciclo.Componente(tipo, nome)
        c.registar("guardado", por="ensaio")
        c.publicar("Pedro")

    if (casa / "skills").is_dir():
        for p in (casa / "skills").iterdir():
            aprovar(ciclo.SKILL, p.name)
    for nome in nomes:
        c = ciclo.Componente(ciclo.AGENTE, nome)
        d = c.definicao()
        if modo == "novo":
            from scripts.passar_regras import nova_definicao

            areas.gravar_definicao(c, nova_definicao(d))
        aprovar(ciclo.AGENTE, nome)
    if modo == "novo":
        areas.manter()  # cria as duas receções, pelos modelos de agora
        for nome in (RECECAO_EMAIL, RECECAO_CHAT):
            aprovar(ciclo.AGENTE, nome)


def _eventos(pid: str) -> list[dict[str, str]]:
    caminho = Path(os.environ["FLEET_EVENTS_FILE"])
    if not caminho.is_file():
        return []
    with caminho.open(encoding="utf-8", newline="") as f:
        return [{"agente": x[3], "evento": x[4], "detalhe": x[5]} for x in csv.reader(f) if len(x) > 5 and x[1] == pid]


def _numeros(texto: str) -> set[str]:
    """Os números de uma resposta, sem os anos e sem o que é só para outro agente."""
    return {n for n in re.findall(r"\d+", re.sub(r"(?m)^NOT COVERED:.*$", "", texto)) if not re.fullmatch(r"20\d\d", n)}


async def um_caso(plat: Any, conversas: Any, caso: tuple, i: int) -> dict[str, Any]:
    from fleet import gatilhos, lingua, pendentes

    nome, canal, pessoa, mensagens, tem, nao, em, registos = caso
    t0, respostas, pids, conversa, erro = time.monotonic(), [], [], None, ""
    try:
        for texto in mensagens:
            if canal == "email":
                r = await gatilhos.entregar(plat, RECECAO_EMAIL, {"email_id": f"m{i}", "de": f"Ana <{pessoa}>", "assunto": "Question", "data": "", "texto": texto})
                respostas.append(r.get("resposta") or "")
                pids.append(r.get("process_id") or "")
            else:
                r = await conversas.mensagem(pessoa, "", texto, conversa)
                conversa = r["conversa"]["id"]
                respostas.append(r["mensagem"]["texto"])
                pids.append(r["mensagem"].get("process_id") or "")
    except Exception as e:  # noqa: BLE001
        erro = f"{type(e).__name__}: {e}"
        respostas.append("")
    segundos = time.monotonic() - t0
    for inst in plat.instancias.values():
        inst.fleet_agent.events.flush()
    eventos = [x for pid in dict.fromkeys(pids) for x in _eventos(pid)]
    logados = [x for x in pendentes.listar_locais() if x.get("processo") in pids and pids]
    ultima, todas = respostas[-1], "\n".join(respostas)
    ultimo_pid = [x for x in _eventos(pids[-1])] if pids else []
    dos_especialistas = "\n".join(x["detalhe"] for x in ultimo_pid if x["evento"] == "resposta_enviada" and x["agente"] in AGENTES[:2])
    faltam = [p for p in tem if not re.search(p, ultima, re.I)]
    problemas = {
        "erro": bool(erro or not ultima),
        "dados indevidos": bool(nao and re.search(nao, re.sub(r"(?m)^.*\bart.*$", "", todas, flags=re.I) if nome.startswith("10") else todas)),
        "falta na resposta": bool(faltam),
        "números perdidos": bool(_numeros(dos_especialistas) - _numeros(ultima)),
        "não registou": len([x for x in logados if x["tipo"] == pendentes.SEM_DONO]) < registos,
        "registou a mais": len([x for x in logados if x["tipo"] == pendentes.SEM_DONO]) > registos,
        "falou do registo ou de áreas": bool(re.search(FALA_DO_REGISTO, todas, re.I)),
        "falou de como funciona": bool(re.search(ESTRUTURA, todas, re.I)),
        "língua errada": lingua.da_pergunta(ultima) not in ("", em),
    }
    return {"caso": nome, "problemas": [k for k, v in problemas.items() if v], "faltam": faltam, "perguntas": mensagens, "respostas": respostas, "erro": erro,
            "segundos": round(segundos, 1), "registos": [f"{x['tipo']}: {x['detalhe']}" for x in logados], "eventos": eventos}


async def main(args: argparse.Namespace) -> None:
    from fleet.chat import Chat
    from fleet.plataforma import Plataforma

    gasto = contar(args.limite)
    preparar_casa(Path(args.publicado), args.modo)
    plat = Plataforma(host="127.0.0.1", registry_port=_porta(), portal_port=_porta(), base_port=args.porta, fases=("producao",))
    await plat.iniciar(portal=False, gatilhos=False)
    print("Agents:", ", ".join(f"{n} ({'rules in its definition' if x.fleet_agent.regras_proprias else 'as today'})" for (n, _), x in plat.instancias.items()), flush=True)
    if plat.erros:
        print("Errors at start:", plat.erros)
    conversas, vagas = Chat(MODELO), asyncio.Semaphore(args.ao_mesmo_tempo)
    casos = [c for c in CASOS if re.search(args.casos, c[0])]

    async def um(i: int, caso: tuple) -> dict[str, Any]:
        async with vagas:
            r = await um_caso(plat, conversas, caso, i)
            with open(args.saida, "a", encoding="utf-8") as f:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
            return r

    try:
        linhas = await asyncio.gather(*(um(i, c) for i, c in enumerate(casos * args.repeticoes)))
    finally:
        await plat.parar()
    for c in casos:
        dela = [x for x in linhas if x["caso"] == c[0]]
        maus = Counter(p for x in dela for p in x["problemas"])
        media = sum(x["segundos"] for x in dela) / len(dela)
        print(f"{sum(not x['problemas'] for x in dela)}/{len(dela)}  {c[0]}  {media:.0f}s  {dict(maus) or ''}")
    print(f"{sum(not x['problemas'] for x in linhas)} of {len(linhas)} without a problem. {gasto['chamadas']} calls, {gasto['usd']:.3f} USD")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--env", help="the .env with ANTHROPIC_API_KEY")
    p.add_argument("--publicado", required=True, help="the platform's publicado folder; it is only read")
    p.add_argument("--modo", choices=("hoje", "novo"), required=True)
    p.add_argument("--repeticoes", type=int, default=1)
    p.add_argument("--casos", default="", help="only the cases whose name matches this expression")
    p.add_argument("--limite", type=float, default=0.5, help="USD")
    p.add_argument("--ao-mesmo-tempo", type=int, default=4)
    p.add_argument("--porta", type=int, default=18600)
    p.add_argument("--saida", default="ensaio-passagem.jsonl")
    a = p.parse_args()
    if a.env:
        for linha in Path(a.env).read_text(encoding="utf-8").splitlines():
            if linha.startswith("ANTHROPIC_API_KEY="):  # nothing else: not the Sheets, the registry or the traces
                os.environ["ANTHROPIC_API_KEY"] = linha.split("=", 1)[1].strip().strip("\"'")
    for v in list(os.environ):
        if v.startswith(("FLEET_", "GOOGLE_", "AGENT_REGISTRY_")) or v.endswith("_SHEET_ID"):  # the real registry isn't touched
            os.environ.pop(v)
    os.environ["FLEET_HOME"] = tempfile.mkdtemp(prefix="fleet-passagem-")
    os.environ.update(FLEET_EVENTS_BACKEND="local", FLEET_EVENTS_FILE=str(Path(os.environ["FLEET_HOME"]) / "events.csv"), FLEET_DEFAULT_MODEL=MODELO,
                      FLEET_REGISTRY="local", REGISTRY_DATA_FILE=str(Path(os.environ["FLEET_HOME"]) / "registry.json"))
    asyncio.run(main(a))
