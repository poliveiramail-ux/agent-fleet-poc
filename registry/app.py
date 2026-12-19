"""Registo A2A: os agentes publicam aqui o seu Agent Card e descobrem-se por capacidade.

Correr localmente:
    uvicorn registry.app:app --port 8000

Endpoints:
    POST   /agents                 regista ou atualiza um Agent Card (também serve de heartbeat)
    GET    /agents                 lista os agentes ativos (?include_stale=true para todos)
    GET    /agents/search?q=...    procura por capacidade (tags, nomes e descrições)
    GET    /agents/{name}          Agent Card de um agente
    DELETE /agents/{name}          retira um agente
    GET    /health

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
    """Tags contam 3, nomes 2, descrições 1."""
    weighted: list[tuple[int, str]] = [(2, card.get("name", "")), (1, card.get("description", ""))]
    for skill in card.get("skills", []):
        weighted += [(3, " ".join(skill.get("tags", []))), (2, skill.get("name", ""))]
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
def register(card: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        parse_agent_card(dict(card))  # valida que é um Agent Card A2A
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"Agent Card inválido: {e}") from e
    name = card.get("name")
    if not name:
        raise HTTPException(status_code=422, detail="Agent Card sem name")
    now = time.time()
    with _lock:
        previous = _agents.get(name)
        _agents[name] = {
            "card": card,
            "registered_at": previous["registered_at"] if previous else now,
            "last_seen": now,
        }
        if previous is None or previous["card"] != card:
            _save()
    return {"status": "ok", "name": name}


@app.get("/agents")
def list_agents(include_stale: bool = False) -> list[dict[str, Any]]:
    with _lock:
        entries = list(_agents.values())
    return [_public(e) for e in entries if include_stale or _is_active(e)]


@app.get("/agents/search")
def search(q: str, limit: int = 10) -> list[dict[str, Any]]:
    query_tokens = _tokens(q)
    with _lock:
        entries = [e for e in _agents.values() if _is_active(e)]
    scored = [(_score(e["card"], query_tokens), e) for e in entries]
    scored = [(s, e) for s, e in scored if s > 0]
    scored.sort(key=lambda item: item[0], reverse=True)
    return [{**_public(e), "score": s} for s, e in scored[:limit]]


@app.get("/agents/{name}")
def get_agent(name: str) -> dict[str, Any]:
    with _lock:
        entry = _agents.get(name)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"Agente '{name}' não registado")
    return _public(entry)


@app.delete("/agents/{name}")
def unregister(name: str) -> dict[str, str]:
    with _lock:
        if _agents.pop(name, None) is not None:
            _save()
    return {"status": "ok"}


def _public(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "card": entry["card"],
        "active": _is_active(entry),
        "last_seen": entry["last_seen"],
        "registered_at": entry["registered_at"],
    }
