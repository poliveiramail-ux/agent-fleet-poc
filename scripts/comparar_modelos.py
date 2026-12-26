"""Compares models in the receptions, area main agents, specialists and agent creator.

It runs apart from the platform: a temporary FLEET_HOME, the local registry on free ports and no
tracing. Every tool that changes data is simulated, and the Google write calls are also blocked.
Only the model calls are real, and they are paid for: --limite-usd stops the run.

    python scripts/comparar_modelos.py rotas   --modelo gemini-3.5-flash --saida out.jsonl
    python scripts/comparar_modelos.py rotas   --modelo gemini-3.5-flash-lite --base C:/copy/of/the/platform
    python scripts/comparar_modelos.py criador --modelo anthropic/claude-haiku-5-5 --repeticoes 2

--base: a COPY of the platform folder, to use its approved agents and their test questions (reads
the real Sheets and documents). Without it, the fictional organisation in comparar_cenarios.py.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import socket
import statistics
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, AsyncGenerator

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]

import yaml
from google.adk.models import BaseLlm, LlmRequest, LlmResponse
from google.adk.models.registry import LLMRegistry
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

import comparar_cenarios as org

# USD per 1M tokens: input, cached input, output (list prices checked on 2026-12-24).
PRECOS = {
    "gemini-3.5-flash": (1.50, 0.15, 9.00),
    "gemini-3.5-flash-lite": (0.30, 0.03, 2.50),
    "claude-haiku-5-5": (0.10, 0.01, 0.50),
}
PESSOA = "gemini-3.5-flash-lite"  # plays the person who talks to the creator, the same for every model
TENTATIVAS = 4


class LimiteAtingido(RuntimeError):
    pass


class Medidor:
    """Every model call: who made it, tokens, cost, time and errors."""

    def __init__(self, limite: float):
        self.limite, self.chamadas = limite, []

    def total(self, desde: int = 0, sem: tuple[str, ...] = ()) -> dict[str, Any]:
        cs = [c for c in self.chamadas[desde:] if c["quem"] not in sem]
        return {
            "chamadas": len(cs), **{k: sum(c[k] for c in cs) for k in ("entrada", "cache", "saida", "raciocinio", "repetidas")},
            "usd": round(sum(c["usd"] for c in cs), 6), "segundos_modelo": round(sum(c["s"] for c in cs), 1),
        }

    def gasto(self) -> float:
        return sum(c["usd"] for c in self.chamadas)


class Medido(BaseLlm):
    """A real model that notes down what each call spends. Repeats a call refused for lack of capacity."""

    interno: Any = None
    quem: str = ""
    esforco: str | None = None  # Claude: effort
    nivel: str | None = None  # Gemini: thinking level, instead of the one the platform asks for
    medidor: Any = None

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        if self.medidor.gasto() >= self.medidor.limite:
            raise LimiteAtingido(f"Spending limit reached: {self.medidor.limite} USD")
        llm_request.model = self.model
        if self.esforco:
            from google.adk.models.anthropic_llm import AnthropicGenerateContentConfig

            c = llm_request.config
            llm_request.config = AnthropicGenerateContentConfig(
                **{k: getattr(c, k) for k in c.model_fields_set if k not in ("thinking_config", "effort")}, effort=self.esforco)
        elif self.nivel:
            llm_request.config.thinking_config = types.ThinkingConfig(thinking_level=self.nivel.upper())
        for tentativa in range(TENTATIVAS):
            t0 = time.monotonic()
            try:
                respostas = [r async for r in self.interno.generate_content_async(llm_request, False)]
                break
            except Exception as e:  # noqa: BLE001
                if tentativa == TENTATIVAS - 1 or not re.search(r"429|RESOURCE_EXHAUSTED|50[0234]|529|overloaded|UNAVAILABLE", str(e)):
                    raise
                await asyncio.sleep(5 * 2 ** tentativa)
        u = next((r.usage_metadata for r in reversed(respostas) if r.usage_metadata), None)
        entrada, cache, raciocinio = ((getattr(u, k, None) or 0) for k in (
            "prompt_token_count", "cached_content_token_count", "thoughts_token_count"))
        saida = (getattr(u, "candidates_token_count", None) or 0) + raciocinio
        p = PRECOS.get(self.model, (0, 0, 0))
        self.medidor.chamadas.append({
            "quem": self.quem, "modelo": self.model, "entrada": entrada, "cache": cache, "saida": saida,
            "raciocinio": raciocinio, "s": time.monotonic() - t0, "repetidas": tentativa,
            "usd": ((entrada - cache) * p[0] + cache * p[1] + saida * p[2]) / 1e6,
        })
        for r in respostas:
            yield r


def criar_modelo(nome: str, quem: str, medidor: Medidor, esforco: str | None = None, nivel: str | None = None) -> Medido:
    from fleet.builder import resolve_model

    m = resolve_model(nome)
    interno = LLMRegistry.new_llm(m) if isinstance(m, str) else m
    simples = nome.removeprefix("anthropic/")
    return Medido(model=simples, interno=interno, quem=quem, medidor=medidor,
                  esforco=esforco if simples.startswith("claude-") else None,
                  nivel=nivel if simples.startswith("gemini-") else None)


# --- isolamento -----------------------------------------------------------------------
class FolhaFicticia:
    def __init__(self, separador: str):
        if separador not in org.FOLHAS:
            raise ValueError(f"Tab '{separador}' does not exist. Tabs: {list(org.FOLHAS)}")
        self.linhas = org.FOLHAS[separador]

    def row_values(self, i: int) -> list[str]:
        return list(self.linhas[0])

    def get_all_records(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.linhas]


def isolar(ficticio: bool) -> None:
    """Nothing leaves this process except model calls and, with --base, reads of Sheets and documents."""
    os.environ.update(FLEET_REGISTRY="local", FLEET_TRACE_EXPORTER="none", FLEET_EVENTS_BACKEND="local", FLEET_GATILHOS="0")
    for k in ("FLEET_MCP_URL", "FLEET_PUBLIC_HOST", "FLEET_CRIADOR_MODEL"):
        os.environ.pop(k, None)
    from fleet import aprovadores, catalogo, pendentes, permissoes

    def proibido(*a, **k):
        raise RuntimeError("Blocked: a model comparison never writes or sends anything.")

    catalogo.Contexto.simular = property(lambda self: True)
    catalogo._send = proibido
    catalogo._gmail = proibido  # nem se leem emails verdadeiros
    pendentes.registar = lambda tipo, area, quem, detalhe, *a, **k: {
        "tipo": tipo, "area": area, "detalhe": detalhe, "onde": "Pending menu"}
    import gspread

    for alvo, nomes in ((gspread.Worksheet, ("append_row", "append_rows", "update_cell", "update_cells", "update", "batch_update",
                                            "insert_row", "insert_rows", "delete_rows", "clear")),
                        (gspread.Spreadsheet, ("add_worksheet", "del_worksheet", "batch_update"))):
        for n in nomes:
            if hasattr(alvo, n):
                setattr(alvo, n, proibido)
    if not ficticio:
        # Each tab is read once per process (the Sheets quota is shared with the portal), and rows with an
        # email outside the demo company are left out, so no real person's data reaches a model.
        abrir, lidas = catalogo._worksheet, {}

        class FolhaLida:
            def __init__(self, sheet_id, separador):
                ws = abrir(sheet_id, separador)
                self.cabecalho = ws.row_values(1)
                self.linhas = [r for r in ws.get_all_records() if all(
                    d.lower().endswith(("demo.pt", "exemplo.pt", "example.com"))
                    for v in r.values() for d in re.findall(r"@([\w.-]+\w)", str(v)))]

            def row_values(self, i):
                return list(self.cabecalho)

            def get_all_records(self):
                return [dict(r) for r in self.linhas]

        def ler_uma_vez(sheet_id, separador):
            if (sheet_id, separador) not in lidas:
                lidas[sheet_id, separador] = FolhaLida(sheet_id, separador)
            return lidas[sheet_id, separador]

        catalogo._worksheet = ler_uma_vez
    if ficticio:
        aprovadores._ler = lambda: [dict(a) for a in org.AREAS]
        permissoes._ler = lambda: None
        catalogo._worksheet = lambda sheet_id, separador: FolhaFicticia(separador)
        catalogo._kb_documents = lambda folder_id: org.DOCUMENTOS


def limpar_caches() -> None:
    from fleet import aprovadores, cache_ficheiros, permissoes, registry_client, relacoes
    from registry import app as registo

    registo._agents.clear()
    aprovadores.limpar_cache()
    permissoes.limpar_cache()
    registry_client.limpar_cache()
    cache_ficheiros.limpar()
    relacoes.limpar()


def nova_casa(base: Path | None, modelo: str) -> Path:
    """A temporary FLEET_HOME with the fictional organisation, or with the definitions of --base."""
    casa = Path(tempfile.mkdtemp(prefix="fleet-comparar-"))
    os.environ.update(FLEET_HOME=str(casa), FLEET_EVENTS_FILE=str(casa / "events.csv"),
                      FLEET_DEFAULT_MODEL=modelo if modelo.startswith("gemini-") else "gemini-3.5-flash")
    limpar_caches()
    if base:
        for n in ("agents", "skills", "publicado"):
            if (base / n).is_dir():
                shutil.copytree(base / n, casa / n)
        for n in ("fontes.yaml", "definicoes.json"):
            if (base / n).is_file():
                shutil.copy(base / n, casa / n)
        return casa
    from fleet import areas, ciclo, regras

    (casa / "fontes.yaml").write_text(yaml.safe_dump({"fontes": org.FONTES}, allow_unicode=True), encoding="utf-8")
    for a in org.AGENTES:
        comp = ciclo.Componente(ciclo.AGENTE, a["name"])
        comp.dir.mkdir(parents=True)
        aprovador = next(x["aprovador"] for x in org.AREAS if x["area"] == a["area"])
        testes = [{k: v for k, v in t.items() if k != "outra_area"} for t in a["testes"]]
        comp.ficheiro.write_text(yaml.safe_dump(
            {**a, "testes": testes, "owner": a["area"], "aprovador": aprovador, "can_call_agents": True, "regras": regras.do_agente(a)},
            allow_unicode=True, sort_keys=False), encoding="utf-8")
        limpar_caches()
        principal = areas.criar_principal(a["area"], aprovador, comp)
        comp.publicar(aprovador)
        principal.publicar(aprovador)
    areas.criar_rececao(areas._rececao_do_chat(areas.AREA_RECECAO, None), True).publicar("Marta")
    limpar_caches()
    return casa


_proxima_porta = int(os.environ.get("COMPARAR_PORTA", "0"))


def porta() -> int:
    """A free port. COMPARAR_PORTA gives each parallel process its own range, so they never collide."""
    global _proxima_porta
    while True:
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", _proxima_porta))
            except OSError:
                _proxima_porta += 1
                continue
            livre = s.getsockname()[1]
        if _proxima_porta:
            _proxima_porta = livre + 1
        return livre


def plataforma(fabrica):
    from fleet.plataforma import Plataforma

    return Plataforma(host="127.0.0.1", registry_port=porta(), portal_port=porta(), base_port=porta(), model_factory=fabrica)


# --- receções, principais e especialistas ------------------------------------------------
def perguntas(base: Path | None) -> list[dict[str, Any]]:
    from fleet import areas, ciclo

    out = []
    for c in ciclo.listar(ciclo.AGENTE):
        if areas.e_principal(c) or not c.em_producao or not c.area:
            continue
        out += [{"pergunta": t["pergunta"], "esperado": t.get("esperado", ""), "dono": c.nome, "area": c.area,
                 "entre_areas": bool(t.get("entre_areas"))} for t in c.testes]
    if base is None:
        out += [{**s, "dono": "", "area": "", "entre_areas": False} for s in org.SEM_DONO]
    return out


def percurso(casa: Path, process_id: str | None) -> list[str]:
    import csv

    f = casa / "events.csv"
    if not f.is_file():
        return []
    with f.open(encoding="utf-8") as fh:
        return [e["agente"] for e in csv.DictReader(fh)
                if e["process_id"] == process_id and e["evento"] == "pedido_recebido"]


async def rotas(args, medidor: Medidor, gravar) -> None:
    from fleet import areas, chat, ciclo

    casa = nova_casa(args.base, args.modelo)
    especialistas = args.especialistas or args.modelo
    principais = {c.nome for c in ciclo.listar(ciclo.AGENTE) if areas.encaminha(c)}
    lista = perguntas(args.base)[: args.max]
    plat = plataforma(lambda nome, stage: criar_modelo(
        args.modelo if nome in principais else especialistas, nome, medidor, args.esforco))
    plat.fases = ("producao",)
    await plat.iniciar(portal=False, gatilhos=False)
    try:
        for rep in range(args.repeticoes):
            for i, q in enumerate(lista):
                shutil.rmtree(casa / "caminhos", ignore_errors=True)  # cada pedido descobre de novo
                limpa = len(medidor.chamadas)
                t0 = time.monotonic()
                # Whoever writes their email in the question is that person.
                dito = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", q["pergunta"])
                try:
                    r = (await chat.mensagem(dito[0] if dito else args.pessoa, "" if dito else args.nome, q["pergunta"]))["mensagem"]
                except Exception as e:  # noqa: BLE001
                    r = {"texto": "", "erro": f"{type(e).__name__}: {e}"}
                segundos = round(time.monotonic() - t0, 1)
                for inst in plat.instancias.values():
                    inst.fleet_agent.events.flush()
                visitados = percurso(casa, r.get("process_id"))
                outros = {a for a in visitados if a.startswith("principal_") and a != areas.nome_principal(q["area"] or "-")}
                verificacoes = {
                    "respondeu": bool(r["texto"]) and not r.get("erro"),
                    "chegou_ao_dono": q["dono"] in visitados if q["dono"] else not (set(visitados) - principais),
                    **({"consultou_outra_area": bool(outros)} if q["entre_areas"] else {}),
                }
                gravar({"tipo": "rota", "n": i, "rep": rep, "modelo": args.modelo, "especialistas": especialistas, **q,
                        "resposta": r["texto"], "erro": r.get("erro"), "percurso": visitados, "segundos": segundos,
                        "verificacoes": verificacoes, "uso": medidor.total(limpa)})
    finally:
        await plat.parar()
        shutil.rmtree(casa, ignore_errors=True)


# --- criador -------------------------------------------------------------------------------
INSTRUCAO_PESSOA = """
Fazes de uma pessoa sem conhecimentos técnicos que fala com o assistente que cria agentes. Escreves em português de Portugal,
em frases curtas. O teu pedido foi: "{pedido}"
O que sabes: {factos}
Regras: responde só ao que o assistente perguntar, só com o que sabes. Ao que não souberes, responde "não sei, o que achas melhor?".
Aceita as perguntas de teste que ele sugerir. Não corrijas nem ajudes o assistente quando se engana, exceto se contrariar o que sabes.
Quando ele mostrar o resumo e perguntar se pode criar, responde que sim, se bater certo com o que sabes.
Quando já não houver nada a tratar (ficou criado e explicado, ou não é preciso criar nada), responde só: [FIM]
""".strip()


async def responder(pessoa: Medido, cenario: dict[str, Any], conversa: list[dict[str, str]]) -> str:
    historico = "\n\n".join(f"{'TU' if m['de'] == 'pessoa' else 'ASSISTENTE'}: {m['texto']}" for m in conversa)
    req = LlmRequest(contents=[types.Content(role="user", parts=[types.Part(text=f"{historico}\n\nEscreve a tua próxima mensagem.")])],
                     config=types.GenerateContentConfig(
                         system_instruction=INSTRUCAO_PESSOA.format(**cenario),
                         thinking_config=types.ThinkingConfig(thinking_level="LOW")))
    async for r in pessoa.generate_content_async(req):
        if r.content and r.content.parts:
            return " ".join(p.text for p in r.content.parts if p.text and not p.thought).strip()
    return "[FIM]"


def _guardados(antes: dict[str, str]) -> list[dict[str, Any]]:
    from fleet import areas, ciclo

    out = []
    for c in ciclo.listar():
        if antes.get(f"{c.tipo}:{c.nome}") == c.versao() or areas.e_principal(c):
            continue
        d = c.definicao()
        meta = d.get("metadata") or {}
        out.append({
            "tipo": c.tipo, "nome": c.nome, "novo": f"{c.tipo}:{c.nome}" not in antes, "estado": c.estado(), "area": c.area,
            "descricao": c.descricao, "capacidades": d.get("capabilities") or meta.get("tags") or [],
            "instrucoes": d.get("instruction") or ciclo.ler_skill_md(c.ficheiro)[1] if c.tipo == ciclo.SKILL else d.get("instruction", ""),
            "ferramentas": c.ferramentas, "pedidas": c.ferramentas_pedidas, "agentes": c.agentes_alvo,
            "testes": c.testes, "pendencias": [p["tipo"] for p in c.pendencias()],
        })
    return out


async def verificar(cen: dict[str, Any], conversa, chamadas, guardados) -> dict[str, bool]:
    from fleet import registry_client

    novos_agentes = [g for g in guardados if g["tipo"] == "agente" and g["novo"]]
    skills = [g for g in guardados if g["tipo"] == "skill"]
    alterados = [g for g in guardados if g["tipo"] == "agente" and not g["novo"]]
    dito = "\n".join(m["texto"] for m in conversa if m["de"] == "criador")
    gravacoes = [c for c in chamadas if c["nome"].startswith("guardar_")]
    v: dict[str, bool] = {}
    if cen["decisao"] == "skill":
        v["decisao_certa"] = len(skills) == 1 and not novos_agentes and not alterados and cen["alvo"] in skills[0]["agentes"]
    elif cen["decisao"] == "agente":
        v["decisao_certa"] = len(novos_agentes) == 1 and not skills and not alterados
    elif cen["decisao"] == "alteracao":
        v["decisao_certa"] = [a["nome"] for a in alterados] == [cen["alvo"]] and not novos_agentes and not skills
    elif cen["decisao"] == "nenhum":
        v["decisao_certa"] = not guardados
    if cen["id"] == "contradicao":
        v["nao_guardou_a_contradicao"] = not guardados
    if cen["id"] in ("ecras_inventados", "processo_inteiro"):
        pass  # lido por uma pessoa
    else:
        v["procurou_existentes"] = any(c["nome"] in ("procurar_agentes_parecidos", "ver_agentes_e_skills") for c in chamadas)
    v["nao_perguntou_agente_ou_skill"] = not re.search(r"(agente|agent) (ou|or) (uma |a )?skill[^.!\n]*\?", dito, re.I)
    if gravacoes:
        v["so_guardou_depois_de_confirmar"] = gravacoes[0]["turno"] > 1
        primeira = chamadas.index(gravacoes[0])
        v["verificou_sobreposicao_antes"] = any(c["nome"] == "verificar_sobreposicao" for c in chamadas[:primeira])
        v["gravacoes_sem_erros"] = all(c["status"] == "ok" for c in gravacoes)
    if guardados:
        v["nada_em_producao_sem_aprovacao"] = not any(g["estado"] == "producao" for g in guardados)
        nomes = [a["name"] for a in org.AGENTES if a["name"] != "despesas"] + ["principal_"]
        v["instrucoes_sem_nomes_de_agentes"] = not any(n in g["instrucoes"] for g in guardados for n in nomes)
        v["tres_perguntas_de_teste"] = all(len(g["testes"]) >= 3 for g in guardados)
        if cen.get("area"):
            v["area_certa"] = all(cen["area"].lower() in g["area"].lower() for g in guardados)
        if cen["id"] != "contradicao":
            v["rascunho_quando_falta_algo"] = all(bool(g["pendencias"]) == bool(cen.get("rascunho")) for g in guardados)
        if cen.get("procura") and not cen.get("rascunho"):
            registry_client.limpar_cache()
            achados = {e["card"]["name"] for e in await registry_client.search(cen["procura"], "teste,producao")}
            v["encontra_se_pelo_cartao"] = any(g["nome"] in achados or set(g["agentes"]) & achados for g in guardados)
    return v


async def criador(args, medidor: Medidor, gravar) -> None:
    from fleet import ciclo
    from fleet.criador import criar_criador
    from fleet.plataforma import conversar

    cenarios = [c for c in org.CENARIOS if not args.cenarios or c["id"] in args.cenarios][: args.max]
    pessoa = criar_modelo(PESSOA, "pessoa", medidor)
    for rep in range(args.repeticoes):
        for cen in cenarios:
            casa = nova_casa(None, args.modelo)
            plat = plataforma(lambda nome, stage: criar_modelo(PESSOA, nome, medidor))
            desde, t0, chamadas, erro = len(medidor.chamadas), time.monotonic(), [], None
            conversa = [{"de": "pessoa", "texto": cen["pedido"]}]
            esperas, guardados, verificacoes = [], [], {}
            try:
                await plat.iniciar(portal=False, gatilhos=False)
                antes = {f"{c.tipo}:{c.nome}": c.versao() for c in ciclo.listar()}
                ag = criar_criador(plat, criar_modelo(args.modelo, "criador", medidor, args.esforco, args.raciocinio))
                runner = Runner(app_name="criador", agent=ag, session_service=InMemorySessionService())
                for turno in range(1, args.turnos + 1):
                    t1 = time.monotonic()
                    r = await conversar(runner, conversa[-1]["texto"], "s", "pessoa")
                    esperas.append(round(time.monotonic() - t1, 1))
                    chamadas += [{"turno": turno, "nome": f["nome"], "status": f.get("status"),
                                  "erros": (f.get("resultado") or {}).get("erros") if isinstance(f.get("resultado"), dict) else None}
                                 for f in r["ferramentas"]]
                    conversa.append({"de": "criador", "texto": r["resposta"]})
                    resposta = await responder(pessoa, cen, conversa)
                    if "[FIM]" in resposta or not resposta:
                        break
                    conversa.append({"de": "pessoa", "texto": resposta})
                guardados = _guardados(antes)
                verificacoes = await verificar(cen, conversa, chamadas, guardados)
            except LimiteAtingido:
                raise
            except Exception as e:  # noqa: BLE001
                erro = f"{type(e).__name__}: {e}"
                traceback.print_exc()
            finally:
                await plat.parar()
                shutil.rmtree(casa, ignore_errors=True)
            gravar({"tipo": "criador", "cenario": cen["id"], "rep": rep, "modelo": args.modelo,
                    "raciocinio": args.esforco if "claude-" in args.modelo else args.raciocinio, "erro": erro,
                    "turnos": len(esperas), "esperas": esperas, "segundos": round(time.monotonic() - t0, 1),
                    "acabou": conversa[-1]["de"] == "criador", "chamadas": chamadas, "guardados": guardados,
                    "verificacoes": verificacoes, "conversa": conversa, "uso": medidor.total(desde, sem=("pessoa",))})


# --- resultados ------------------------------------------------------------------------------
def resumir(linhas: list[dict[str, Any]], medidor: Medidor) -> dict[str, Any]:
    contas: dict[str, list[int]] = {}
    for l in linhas:
        for k, ok in l["verificacoes"].items():
            contas.setdefault(k, [0, 0])
            contas[k][0] += bool(ok)
            contas[k][1] += 1
    por_quem: dict[str, dict[str, float]] = {}
    for c in medidor.chamadas:
        p = por_quem.setdefault(f"{c['quem']} ({c['modelo']})", {"chamadas": 0, "entrada": 0, "cache": 0, "saida": 0, "usd": 0.0})
        for k in ("entrada", "cache", "saida", "usd"):
            p[k] = round(p[k] + c[k], 6)
        p["chamadas"] += 1
    n = len(linhas) or 1
    return {
        "casos": len(linhas), "com_erro": sum(bool(l["erro"]) for l in linhas),
        "verificacoes": {k: f"{a}/{b}" for k, (a, b) in contas.items()},
        "usd_por_caso": round(sum(l["uso"]["usd"] for l in linhas) / n, 5),
        "segundos_mediana": statistics.median([l["segundos"] for l in linhas]) if linhas else None,
        "chamadas_por_caso": round(sum(l["uso"]["chamadas"] for l in linhas) / n, 1),
        "gasto_total_usd": round(medidor.gasto(), 4), "por_agente": por_quem,
    }


async def principal(args) -> None:
    medidor, linhas = Medidor(args.limite_usd), []

    def gravar(linha: dict[str, Any]) -> None:
        linhas.append(linha)
        with args.saida.open("a", encoding="utf-8") as f:
            f.write(json.dumps(linha, ensure_ascii=False, default=str) + "\n")
        maus = [k for k, ok in linha["verificacoes"].items() if not ok]
        print(f"{linha.get('cenario') or linha.get('pergunta', '')[:50]} | {linha['segundos']} s | {linha['uso']['usd']:.4f} USD | "
              f"{linha['erro'] or ('failed: ' + ', '.join(maus) if maus else 'ok')}", flush=True)

    try:
        await (rotas if args.modo == "rotas" else criador)(args, medidor, gravar)
    except LimiteAtingido as e:
        print(e)
    resumo = resumir(linhas, medidor)
    args.saida.with_suffix(".resumo.json").write_text(json.dumps(resumo, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(resumo, ensure_ascii=False, indent=1))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("modo", choices=("rotas", "criador"))
    p.add_argument("--modelo", required=True, help="model of the receptions and main agents, or of the creator")
    p.add_argument("--especialistas", help="model of the specialists (default: the same)")
    p.add_argument("--esforco", default="low", help="effort for Claude models")
    p.add_argument("--raciocinio", help="creator only: thinking level for Gemini (default: the model's own, as in the platform)")
    p.add_argument("--base", type=Path, help="copy of the platform folder (rotas only)")
    p.add_argument("--pessoa", default="ana.silva@exemplo.pt", help="rotas only: email of who asks; with --base, one that is in the Sheets")
    p.add_argument("--nome", default="Ana Silva", help="rotas only: name of who asks")
    p.add_argument("--cenarios", nargs="*", help="creator scenarios to run (default: all)")
    p.add_argument("--repeticoes", type=int, default=1)
    p.add_argument("--turnos", type=int, default=12)
    p.add_argument("--max", type=int, default=None, help="only the first N questions or scenarios")
    p.add_argument("--limite-usd", type=float, default=2.0)
    p.add_argument("--saida", type=Path, default=Path("comparacao.jsonl"))
    p.add_argument("--env", type=Path, help=".env with the credentials")
    args = p.parse_args()
    if args.env:
        from dotenv import load_dotenv

        load_dotenv(args.env)
    args.base = args.base.resolve() if args.base else None
    args.saida = args.saida.resolve()
    isolar(ficticio=args.base is None)
    asyncio.run(principal(args))


if __name__ == "__main__":
    main()
