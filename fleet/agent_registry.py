"""Registo de agentes no Google Agent Registry (Gemini Enterprise Agent Platform).

Os agentes correm nos nossos contentores (ou no PC); o Agent Registry guarda só o
Agent Card de cada um e serve a pesquisa. As chamadas entre agentes continuam
diretas, pelo URL que está no cartão.

Cada agente é registado à mão (registo manual) como um Service com o cartão A2A
em JSON. A Google não vai buscar o URL, por isso servem endereços internos
(http://agentes:8101/, http://localhost:8101/...).

Fases: a cópia de teste de um agente é registada com o identificador
`teste-<nome>` e a etiqueta TAG_TESTE na primeira skill do cartão. As pesquisas
dos agentes de produção ignoram-na; só as cópias de teste a veem.

Configuração (.env):
    FLEET_REGISTRY=agent_registry
    GOOGLE_CLOUD_PROJECT=<id do projeto>       (ou AGENT_REGISTRY_PROJECT)
    AGENT_REGISTRY_LOCATION=global
Credenciais: as do `gcloud auth application-default login` (ou uma conta de serviço
com o papel roles/agentregistry.editor).

Cache: cada chamada ao Agent Registry demora cerca de 1 s. Os cartões e as pesquisas
ficam em memória durante FLEET_REGISTRY_CACHE_SECONDS (omissão 60; 0 desliga). Um
registo ou uma remoção feitos neste processo limpam a cache; os feitos noutro
contentor só se veem aqui quando a cache expira. Os pedidos reutilizam a mesma
ligação HTTPS.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import re
import threading
import time
import unicodedata
from typing import Any

import httpx

from .agent_card import apresentacao

logger = logging.getLogger(__name__)

API = "https://agentregistry.googleapis.com/v1"
PRODUCAO = "producao"
TESTE = "teste"
TAG_TESTE = "fleet-fase-teste"
# Palavras demasiado comuns para ajudar a pesquisa.
_STOP = {
    "para", "com", "sem", "uma", "uns", "umas", "dos", "das", "que", "por", "como",
    "sobre", "num", "numa", "the", "and", "for", "pedido", "pedidos", "agente",
}

_creds = None
# Os primeiros pedidos saem em paralelo, cada um na sua thread: só uma obtém o token.
_creds_lock = threading.Lock()
# (tipo, chave...) -> (quando expira, valor)
_cache: dict[tuple, tuple[float, Any]] = {}
# Um cliente HTTP por event loop (reutiliza a ligação HTTPS).
_clients: dict[int, tuple[asyncio.AbstractEventLoop, httpx.AsyncClient]] = {}


def project() -> str:
    p = os.environ.get("AGENT_REGISTRY_PROJECT") or os.environ.get("GOOGLE_CLOUD_PROJECT")
    if not p:
        raise RuntimeError("Defina GOOGLE_CLOUD_PROJECT (ou AGENT_REGISTRY_PROJECT) no .env")
    return p


def location() -> str:
    return os.environ.get("AGENT_REGISTRY_LOCATION", "global")


def parent() -> str:
    return f"projects/{project()}/locations/{location()}"


def console_url() -> str:
    return f"https://console.cloud.google.com/agent-platform/agent-registry?project={project()}"


# --- identificadores e fases --------------------------------------------------
def service_id(name: str, stage: str = PRODUCAO) -> str:
    """Nome do agente -> id do Service (4 a 63 caracteres: minúsculas, dígitos e hífens)."""
    base = re.sub(r"[^a-z0-9-]+", "-", name.lower().replace("_", "-")).strip("-")
    sid = f"{TESTE}-{base}" if stage == TESTE else base
    if not sid[:1].isalpha():
        sid = f"a-{sid}"
    if len(sid) < 4:
        sid = f"{sid}-agt"
    return sid[:63].rstrip("-")


def card_for_stage(card: dict[str, Any], stage: str) -> dict[str, Any]:
    """Cópia do cartão marcada com a fase (só a fase de teste leva marca)."""
    card = copy.deepcopy(card)
    if stage == TESTE and card.get("skills"):
        tags = card["skills"][0].setdefault("tags", [])
        if TAG_TESTE not in tags:
            tags.append(TAG_TESTE)
    return card


def stage_of(card: dict[str, Any]) -> str:
    for s in card.get("skills", []):
        if TAG_TESTE in s.get("tags", []):
            return TESTE
    return PRODUCAO


def clean_card(card: dict[str, Any]) -> dict[str, Any]:
    """Tira a marca de fase antes de entregar o cartão ao cliente A2A."""
    card = copy.deepcopy(card)
    for s in card.get("skills", []):
        if TAG_TESTE in s.get("tags", []):
            s["tags"] = [t for t in s["tags"] if t != TAG_TESTE]
    return card


def _fold(text: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c)
    )


def search_string(query: str) -> str:
    """Frase livre -> pesquisa por palavras-chave com OR e prefixos (ex.: 'féria* OR feria*')."""
    words: list[str] = []
    for w in re.findall(r"\w+", query.lower()):
        if len(w) < 3 or w in _STOP:
            continue
        for v in (w, _fold(w)):
            term = f"{v}*"
            if term not in words:
                words.append(term)
    return " OR ".join(words[:12])


def _palavras(query: str) -> list[str]:
    """As mesmas palavras que vão na pesquisa: sem as curtas nem as vazias de sentido."""
    return [_fold(w) for w in re.findall(r"\w+", query.lower()) if len(w) >= 3 and w not in _STOP]


def _score(card: dict[str, Any], query: str) -> int:
    """Palavras do pedido que estão no que o cartão diz que o agente faz (o nome não conta)."""
    text = _fold(" ".join(apresentacao(card)))
    return sum(1 for w in _palavras(query) if w in text)


# --- cache --------------------------------------------------------------------
def cache_seconds() -> float:
    return float(os.environ.get("FLEET_REGISTRY_CACHE_SECONDS", "60"))


def _da_cache(chave: tuple) -> Any:
    entrada = _cache.get(chave)
    if entrada is None or entrada[0] < time.monotonic():
        return None
    return copy.deepcopy(entrada[1])


def _para_cache(chave: tuple, valor: Any) -> None:
    if cache_seconds() > 0 and valor:
        _cache[chave] = (time.monotonic() + cache_seconds(), copy.deepcopy(valor))


def limpar_cache() -> None:
    _cache.clear()


# --- HTTP ---------------------------------------------------------------------
def _headers(creds) -> dict[str, str]:
    quota = getattr(creds, "quota_project_id", None) or project()
    return {"Authorization": f"Bearer {creds.token}", "x-goog-user-project": quota}


def _headers_sync() -> dict[str, str]:
    global _creds
    import google.auth
    from google.auth.transport.requests import Request

    with _creds_lock:
        if _creds is None:
            _creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        if not _creds.valid:
            _creds.refresh(Request())
        return _headers(_creds)


def _client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    for k, (lp, _c) in list(_clients.items()):
        if lp.is_closed():
            _clients.pop(k, None)
    entrada = _clients.get(id(loop))
    if entrada is None or entrada[0] is not loop or entrada[1].is_closed:
        entrada = (loop, httpx.AsyncClient(timeout=20))
        _clients[id(loop)] = entrada
    return entrada[1]


async def _request(method: str, path: str, **kwargs) -> httpx.Response:
    # Só vai a uma thread quando o token tem de ser obtido ou renovado.
    if _creds is not None and _creds.valid:
        headers = _headers(_creds)
    else:
        headers = await asyncio.to_thread(_headers_sync)
    return await _client().request(method, f"{API}/{path}", headers=headers, **kwargs)


async def _wait_operation(op: dict[str, Any], timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while not op.get("done") and op.get("name") and time.monotonic() < deadline:
        await asyncio.sleep(1)
        r = await _request("GET", op["name"])
        if r.status_code >= 400:
            return
        op = r.json()
    if op.get("error"):
        raise RuntimeError(f"Agent Registry: {op['error']}")


# --- API usada por fleet.registry_client --------------------------------------
async def get_service(name: str, stage: str = PRODUCAO) -> dict[str, Any] | None:
    r = await _request("GET", f"{parent()}/services/{service_id(name, stage)}")
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()


def _url(card: dict[str, Any]) -> str:
    return next((str(i.get("url", "")) for i in card.get("supportedInterfaces") or []), "")


async def _libertar_url(card: dict[str, Any]) -> list[str]:
    """Tira do registo as outras cópias de teste que ainda lá estão com o endereço desta.

    O Agent Registry recusa dois agentes com o mesmo endereço, e os das cópias de teste são dados por ordem de
    arranque. Se dois trocarem, cada um fica à espera do outro para sempre, e quem chamasse um chegava ao outro.
    Este processo já está a servir o endereço, por isso a outra entrada é antiga: a cópia, se ainda
    correr, volta a registar-se com o endereço certo (registry_client.keep_registered)."""
    out = []
    for a in await _search_raw(""):
        outro = (a.get("card") or {}).get("content") or {}
        if not outro.get("name") or outro["name"] == card["name"] or stage_of(outro) != TESTE:
            continue
        # A pesquisa pode vir atrasada: confirma-se no próprio registo.
        atual = ((await get_service(outro["name"], TESTE) or {}).get("agentSpec") or {}).get("content") or {}
        if _url(atual) == _url(card):
            logger.info("%s still had the address of %s: taken off the registry", outro["name"], card["name"])
            await unregister(outro["name"], TESTE)
            out.append(outro["name"])
    return out


async def register(card: dict[str, Any], stage: str = PRODUCAO) -> bool:
    """Cria ou atualiza o Service do agente. Não faz nada se o cartão não mudou."""
    try:
        try:
            await _escrever(card, stage)
        except RuntimeError as e:
            if stage != TESTE or "already in use" not in str(e) or not await _libertar_url(card):
                raise
            await _escrever(card, stage)
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not register '%s' in Agent Registry: %s", service_id(card["name"], stage), e)
        return False


async def _escrever(card: dict[str, Any], stage: str) -> None:
    content = card_for_stage(card, stage)
    body = {
        "displayName": (card["name"] if stage == PRODUCAO else f"{card['name']} (test)")[:63],
        "description": card.get("description", "")[:2048],
        "agentSpec": {"type": "A2A_AGENT_CARD", "content": content},
    }
    sid = service_id(card["name"], stage)
    current = await get_service(card["name"], stage)
    if current is None:
        r = await _request("POST", f"{parent()}/services", params={"serviceId": sid}, json=body)
    elif (current.get("agentSpec") or {}).get("content") == content and current.get(
        "description", ""
    ) == body["description"]:
        return
    else:
        r = await _request(
            "PATCH",
            f"{parent()}/services/{sid}",
            params={"updateMask": "displayName,description,agentSpec"},
            json=body,
        )
    if r.status_code >= 400:
        raise RuntimeError(f"{r.status_code} {r.text[:300]}")
    limpar_cache()
    await _wait_operation(r.json())
    limpar_cache()


async def register_mcp_server(name: str, url: str, description: str, toolspec_json: str) -> bool:
    """Cria ou atualiza o Service de um servidor MCP (com a lista de ferramentas).

    mcpServerSpec.content é um objeto JSON (protobuf Struct), não texto.
    """
    spec = json.loads(toolspec_json)
    body = {
        "displayName": name[:63],
        "description": description[:2048],
        "interfaces": [{"url": url, "protocolBinding": "JSONRPC"}],
        "mcpServerSpec": {"type": "TOOL_SPEC", "content": spec},
    }
    sid = service_id(name, PRODUCAO)
    try:
        r = await _request("GET", f"{parent()}/services/{sid}")
        if r.status_code == 404:
            r = await _request("POST", f"{parent()}/services", params={"serviceId": sid}, json=body)
        elif r.status_code < 400:
            atual = r.json()
            if (atual.get("mcpServerSpec") or {}).get("content") == spec and atual.get("interfaces") == body["interfaces"]:
                return True
            r = await _request("PATCH", f"{parent()}/services/{sid}",
                               params={"updateMask": "displayName,description,interfaces,mcpServerSpec"}, json=body)
        if r.status_code >= 400:
            logger.warning("Agent Registry recusou o servidor MCP %s: %s %s", sid, r.status_code, r.text[:300])
            return False
        await _wait_operation(r.json())
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not register the MCP server '%s' in Agent Registry: %s", sid, e)
        return False


async def unregister(name: str, stage: str = PRODUCAO) -> None:
    sid = service_id(name, stage)
    limpar_cache()
    try:
        r = await _request("DELETE", f"{parent()}/services/{sid}")
        if r.status_code not in (200, 404):
            logger.warning("Could not remove %s: %s %s", sid, r.status_code, r.text[:300])
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not remove %s from Agent Registry: %s", sid, e)


async def _search_raw(text: str) -> list[dict[str, Any]]:
    agents: list[dict[str, Any]] = []
    token = None
    for _ in range(5):  # até 500 resultados chega para o protótipo
        body: dict[str, Any] = {"pageSize": 100}
        if text:
            body["searchString"] = text
        if token:
            body["pageToken"] = token
        r = await _request("POST", f"{parent()}/agents:search", json=body)
        r.raise_for_status()
        data = r.json()
        agents += data.get("agents", [])
        token = data.get("nextPageToken")
        if not token:
            break
    return agents


async def search(query: str, stages: list[str]) -> list[dict[str, Any]]:
    """Agentes com a capacidade pedida, nas fases pedidas (por ordem de preferência)."""
    chave = ("search", " ".join(query.lower().split()), tuple(stages))
    if (guardado := _da_cache(chave)) is not None:
        return guardado
    text = search_string(query)
    try:
        agents = await _search_raw(text)
    except httpx.HTTPStatusError:
        if not text:
            raise
        agents = await _search_raw(query)  # se a sintaxe com OR/prefixos não for aceite
    best: dict[str, dict[str, Any]] = {}
    for a in agents:
        card = (a.get("card") or {}).get("content")
        if not card or not card.get("name"):
            continue
        st = stage_of(card)
        if st not in stages:
            continue
        card = clean_card(card)
        entry = {"card": card, "stage": st, "score": _score(card, query)}
        if _palavras(query) and not entry["score"]:
            continue  # o Agent Registry também procura no nome: só o nome não chega
        prev = best.get(card["name"])
        if prev is None or stages.index(st) < stages.index(prev["stage"]):
            best[card["name"]] = entry
    out = sorted(best.values(), key=lambda e: -e["score"])
    _para_cache(chave, out)
    return out


async def get_card(name: str, stages: list[str]) -> dict[str, Any] | None:
    chave = ("card", name, tuple(stages))
    if (guardado := _da_cache(chave)) is not None:
        return guardado
    for st in stages:
        svc = await get_service(name, st)
        card = ((svc or {}).get("agentSpec") or {}).get("content")
        if card:
            card = clean_card(card)
            _para_cache(chave, card)
            return card
    return None
