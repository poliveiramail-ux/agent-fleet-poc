"""Chamadas entre agentes observadas (quem chamou quem, em que fase).

Guardadas em memória no processo da plataforma (fleet arrancar), onde correm
todos os agentes, e mostradas no portal na fase de teste. O registo completo de
cada processo continua no registo de eventos (Sheet ou CSV).
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any

_lock = threading.Lock()
_chamadas: deque[dict[str, Any]] = deque(maxlen=2000)


def registar(de: str, para: str, stage: str, pedido: str = "") -> None:
    with _lock:
        _chamadas.append(
            {"de": de, "para": para, "stage": stage, "pedido": pedido[:200], "em": time.time()}
        )


def chamadas(agente: str | None = None) -> list[dict[str, Any]]:
    with _lock:
        items = list(_chamadas)
    if agente:
        items = [c for c in items if agente in (c["de"], c["para"])]
    return items


def limpar() -> None:
    with _lock:
        _chamadas.clear()
