"""Registo A2A: os agentes publicam aqui o seu Agent Card e descobrem-se por capacidade.

Correr localmente:
    uvicorn registry.app:app --port 8000

Endpoints:
    POST   /agents?stage=...       regista ou atualiza um Agent Card (também serve de heartbeat)
    GET    /agents?stage=...       lista os agentes ativos (?include_stale=true para todos)
    GET    /agents/search?q=...    procura por capacidade (tags, skills e descrições)
    GET    /agents/{name}?stage=.. Agent Card de um agente
    DELETE /agents/{name}?stage=.. retira um agente
    GET    /health

Fases (stage): cada agente regista-se como `producao` (omissão) ou `teste`.
Pesquisas e listas mostram só `producao`, a não ser que se peça outra fase
(?stage=teste,producao ou ?stage=todos). Assim, um agente em teste não é
encontrado pelos agentes de produção; só as cópias de teste o veem.

Um agente que deixa de enviar heartbeat durante REGISTRY_TTL_SECONDS (omissão 90)
deixa de aparecer nas pesquisas. Se REGISTRY_DATA_FILE estiver definido, o registo
é guardado nesse ficheiro JSON e sobrevive a reinícios.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any

from a2a.client.card_resolver import parse_agent_card
from fastapi import Body, FastAPI, HTTPException

TTL_SECONDS = float(os.environ.get("REGISTRY_TTL_SECONDS", "90"))
DATA_FILE = os.environ.get("REGISTRY_DATA_FILE")

app = FastAPI(title="Agent Fleet — Registo A2A")
_lock = threading.Lock()
_agents: dict[str, dict[str, Any]] = {}

PRODUCAO = "producao"
STAGES = ("producao", "teste")


def _key(name: str, stage: str) -> str:
    return name if stage == PRODUCAO else f"{name}@{stage}"


def _check_stage(stage: str) -> str:
    if stage not in STAGES:
        raise HTTPException(status_code=422, detail=f"stage must be one of {STAGES}")
    return stage


def _stages(value: str) -> list[str]:
    """'teste,producao' -> ['teste', 'producao'] (por ordem de preferência); 'todos' -> todas."""
    if value == "todos":
        return list(STAGES)
    return [_check_stage(v.strip()) for v in value.split(",") if v.strip()]


def _stage_of(entry: dict[str, Any]) -> str:
    return entry.get("stage", PRODUCAO)


# --- persistência ------------------------------------------------------------
def _load() -> None:
    if DATA_FILE and Path(DATA_FILE).is_file():
        _agents.update(json.loads(Path(DATA_FILE).read_text(encoding="utf-8")))


def _save() -> None:
    if DATA_FILE:
        path = Path(DATA_FILE)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(_agents, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)


_load()


# --- pesquisa ----------------------------------------------------------------
def _normalize(text: str) -> str:
    """Minúsculas e sem acentos, para "férias" encontrar "ferias"."""
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def _tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", _normalize(text)) if len(t) > 2}


def _score(card: dict[str, Any], query_tokens: set[str]) -> int:
    """Tags contam 3, nomes das skills 2, descrições 1. O nome do agente não conta: é encontrado pelo que faz."""
    weighted: list[tuple[int, str]] = [(1, card.get("description", ""))]
    for skill in card.get("skills", []):
        weighted.append((3, " ".join(skill.get("tags", []))))
        if skill.get("name") != card.get("name"):  # a primeira skill do cartão é o próprio agente
            weighted.append((2, skill.get("name", "")))
        weighted.append((1, skill.get("description", "")))
    score = 0
    for weight, text in weighted:
        score += weight * len(query_tokens & _tokens(text))
    return score


def _is_active(entry: dict[str, Any]) -> bool:
    return time.time() - entry["last_seen"] <= TTL_SECONDS


# --- endpoints ---------------------------------------------------------------
@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/agents")
def register(card: dict[str, Any] = Body(...), stage: str = PRODUCAO) -> dict[str, Any]:
    _check_stage(stage)
    try:
        parse_agent_card(dict(card))  # valida que é um Agent Card A2A
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"Invalid Agent Card: {e}") from e
    name = card.get("name")
    if not name:
        raise HTTPException(status_code=422, detail="Agent Card without name")
    now = time.time()
    key = _key(name, stage)
    with _lock:
        previous = _agents.get(key)
        _agents[key] = {
            "card": card,
            "stage": stage,
            "registered_at": previous["registered_at"] if previous else now,
            "last_seen": now,
        }
        if previous is None or previous["card"] != card:
            _save()
    return {"status": "ok", "name": name, "stage": stage}


@app.get("/agents")
def list_agents(include_stale: bool = False, stage: str = PRODUCAO) -> list[dict[str, Any]]:
    wanted = _stages(stage)
    with _lock:
        entries = list(_agents.values())
    return [
        _public(e)
        for e in entries
        if _stage_of(e) in wanted and (include_stale or _is_active(e))
    ]


@app.get("/agents/search")
def search(q: str, limit: int = 10, stage: str = PRODUCAO) -> list[dict[str, Any]]:
    """Procura por capacidade. Com várias fases, um agente aparece uma vez, na primeira fase pedida."""
    wanted = _stages(stage)
    query_tokens = _tokens(q)
    with _lock:
        entries = [e for e in _agents.values() if _is_active(e) and _stage_of(e) in wanted]
    best: dict[str, dict[str, Any]] = {}
    for e in sorted(entries, key=lambda e: wanted.index(_stage_of(e))):
        best.setdefault(e["card"]["name"], e)
    scored = [(_score(e["card"], query_tokens), e) for e in best.values()]
    scored = [(s, e) for s, e in scored if s > 0]
    scored.sort(key=lambda item: item[0], reverse=True)
    return [{**_public(e), "score": s} for s, e in scored[:limit]]


@app.get("/agents/{name}")
def get_agent(name: str, stage: str = PRODUCAO) -> dict[str, Any]:
    """Com várias fases (ex.: teste,producao) devolve a primeira que existir."""
    with _lock:
        for st in _stages(stage):
            entry = _agents.get(_key(name, st))
            if entry is not None:
                return _public(entry)
    raise HTTPException(status_code=404, detail=f"Agent '{name}' not registered ({stage})")


@app.delete("/agents/{name}")
def unregister(name: str, stage: str = PRODUCAO) -> dict[str, str]:
    with _lock:
        if _agents.pop(_key(name, _check_stage(stage)), None) is not None:
            _save()
    return {"status": "ok"}


def _public(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "card": entry["card"],
        "stage": _stage_of(entry),
        "active": _is_active(entry),
        "last_seen": entry["last_seen"],
        "registered_at": entry["registered_at"],
    }
