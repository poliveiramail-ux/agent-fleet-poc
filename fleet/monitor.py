"""Monitorização: lê o registo de eventos e mostra chamadas por agente e o percurso de cada pedido.

Fonte: o mesmo registo onde os agentes escrevem (fleet/events.py): o CSV local
ou a Google Sheet Registo-Processos, conforme FLEET_EVENTS_BACKEND. Cada linha
tem o process id, por isso um pedido que passa por vários agentes junta-se pelo
process id. Eventos de uma cópia de teste têm o agente como "nome@teste".
"""

from __future__ import annotations

import csv
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .events import HEADER, open_worksheet

_cache: dict[str, Any] = {"em": 0.0, "eventos": []}
CACHE_SECONDS = 10


def ler_eventos(force: bool = False) -> list[dict[str, str]]:
    backend = os.environ.get("FLEET_EVENTS_BACKEND", "local").lower()
    if backend == "sheet":
        if not force and time.time() - _cache["em"] < CACHE_SECONDS:
            return _cache["eventos"]
        rows = open_worksheet().get_all_records()
        eventos = [{k: str(r.get(k, "")) for k in HEADER} for r in rows]
        _cache.update(em=time.time(), eventos=eventos)
        return eventos
    if backend == "none":
        return []
    path = Path(os.environ.get("FLEET_EVENTS_FILE", "process-events.csv"))
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", newline="") as f:
        return [{k: r.get(k, "") or "" for k in HEADER} for r in csv.DictReader(f)]


def separar(agente: str) -> tuple[str, str]:
    """'faltas@teste' -> ('faltas', 'teste'); 'faltas' -> ('faltas', 'producao')."""
    nome, _, stage = agente.partition("@")
    return nome, stage or "producao"


def _ts(valor: str) -> float:
    try:
        return datetime.fromisoformat(valor).timestamp()
    except ValueError:
        return 0.0


def _canal(detalhe: str) -> tuple[str, str]:
    m = re.match(r"via (.+?): (.*)", detalhe, re.S)
    return (m.group(1), m.group(2)) if m else ("", detalhe)


def resumo(eventos: list[dict[str, str]], stage: str | None = None, limite: int = 100) -> dict[str, Any]:
    """Chamadas por agente e lista dos pedidos mais recentes."""
    por_agente: dict[tuple[str, str], dict[str, Any]] = {}
    processos: dict[str, list[dict[str, str]]] = {}
    for e in eventos:
        nome, st = separar(e["agente"])
        if stage and st != stage:
            continue
        a = por_agente.setdefault((nome, st), {
            "agente": nome, "stage": st, "pedidos": 0, "de_outros_agentes": 0,
            "chamadas_a_outros": 0, "ferramentas": 0, "simuladas": 0, "erros": 0, "ultimo": "",
        })
        ev = e["evento"]
        if ev == "pedido_recebido":
            a["pedidos"] += 1
            if _canal(e["detalhe"])[0].startswith(("agent ", "agente ")):
                a["de_outros_agentes"] += 1
        elif ev == "chamada_agente":
            a["chamadas_a_outros"] += 1
        elif ev == "ferramenta":
            a["ferramentas"] += 1
        elif ev == "acao_simulada":
            a["simuladas"] += 1
        if ev.startswith("erro") or "[erro]" in e["detalhe"] or "[error]" in e["detalhe"]:
            a["erros"] += 1
        a["ultimo"] = max(a["ultimo"], e["timestamp"])
        if e["process_id"]:
            processos.setdefault(e["process_id"], []).append(e)

    lista = []
    for pid, evs in processos.items():
        evs.sort(key=lambda e: e["timestamp"])
        entrada = next((e for e in evs if e["evento"] == "pedido_recebido"), evs[0])
        canal, pergunta = _canal(entrada["detalhe"])
        nome, st = separar(entrada["agente"])
        agentes = list(dict.fromkeys(separar(e["agente"])[0] for e in evs))
        respondido = any(
            e["evento"] == "resposta_enviada" and e["agente"] == entrada["agente"] for e in evs
        )
        erros = sum(1 for e in evs if e["evento"].startswith("erro") or "[erro]" in e["detalhe"])
        lista.append({
            "process_id": pid,
            "inicio": evs[0]["timestamp"],
            "duracao_s": round(_ts(evs[-1]["timestamp"]) - _ts(evs[0]["timestamp"]), 1),
            "entrada": canal,
            "agente": nome,
            "stage": st,
            "pergunta": pergunta[:200],
            "agentes": agentes,
            "passos": len(evs),
            "estado": "erro" if erros else ("respondido" if respondido else "em curso"),
        })
    lista.sort(key=lambda p: p["inicio"], reverse=True)
    agentes_lista = sorted(por_agente.values(), key=lambda a: (-a["pedidos"], a["agente"]))
    return {"agentes": agentes_lista, "processos": lista[:limite], "total_processos": len(lista)}


def percurso(eventos: list[dict[str, str]], process_id: str) -> dict[str, Any]:
    """Passos de um pedido, por ordem, prontos a desenhar como diagrama de sequência.

    Cada passo tem: de, para (raias: "entrada", nome de agente, "saida"), tipo e texto.
    """
    evs = sorted((e for e in eventos if e["process_id"] == process_id), key=lambda e: e["timestamp"])
    if not evs:
        return {"process_id": process_id, "raias": [], "passos": [], "eventos": []}
    raias: list[str] = []
    passos: list[dict[str, Any]] = []

    def raia(nome: str) -> str:
        if nome not in raias:
            raias.append(nome)
        return nome

    primeiro = separar(evs[0]["agente"])[0]
    raia("entrada")
    for e in evs:
        agente = raia(separar(e["agente"])[0])
        ev, det = e["evento"], e["detalhe"]
        base = {"em": e["timestamp"], "evento": ev, "stage": separar(e["agente"])[1]}
        if ev == "pedido_recebido":
            canal, texto = _canal(det)
            if canal.startswith(("agent ", "agente ")):
                continue  # já desenhado como chamada_agente do outro lado
            passos.append({**base, "de": "entrada", "para": agente, "tipo": "pedido", "titulo": f"Request ({canal or 'entry'})", "texto": texto})
        elif ev == "chamada_agente":
            alvo, _, texto = det.partition(": ")
            passos.append({**base, "de": agente, "para": raia(alvo), "tipo": "chamada", "titulo": f"Asks {alvo} for help", "texto": texto})
        elif ev == "resposta_agente":
            alvo, _, texto = det.partition(": ")
            passos.append({**base, "de": raia(alvo), "para": agente, "tipo": "resposta_agente", "titulo": f"Answer from {alvo}", "texto": texto})
        elif ev == "resposta_enviada":
            if agente == primeiro:
                passos.append({**base, "de": agente, "para": raia("saida"), "tipo": "resposta", "titulo": "Final answer", "texto": det})
        elif ev == "ferramenta":
            nome = det.split(" ", 1)[0]
            m = re.search(r"\[(\w+)\]", det)
            estado = m.group(1) if m else "ok"
            if nome in ("call_agent", "find_agents"):
                if nome == "find_agents":
                    passos.append({**base, "de": agente, "para": agente, "tipo": "ferramenta", "estado": estado, "titulo": "Searches the registry for agents", "texto": det})
                continue
            passos.append({**base, "de": agente, "para": agente, "tipo": "ferramenta", "estado": estado, "titulo": nome, "texto": det})
        elif ev in ("caminho_guardado", "caminho_esquecido"):
            alvo, _, texto = det.partition(": ")
            titulo = f"Remembers {alvo} for next time" if ev == "caminho_guardado" else f"Forgets {alvo}: will search again"
            passos.append({**base, "de": agente, "para": agente, "tipo": "ferramenta", "estado": "ok", "titulo": titulo, "texto": texto})
        elif ev == "acao_travada":
            alvo, _, texto = det.partition(": ")
            passos.append({**base, "de": agente, "para": agente, "tipo": "erro", "titulo": f"Stopped by the platform: {alvo}", "texto": texto})
        elif ev.startswith("erro"):
            passos.append({**base, "de": agente, "para": agente, "tipo": "erro", "titulo": ev, "texto": det})
    # Entrada à esquerda, saída à direita.
    raias = ["entrada"] + [r for r in raias if r not in ("entrada", "saida")] + (["saida"] if "saida" in raias else [])
    return {"process_id": process_id, "raias": raias, "passos": passos, "eventos": evs}
