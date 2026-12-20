"""Cache das definições lidas do disco (agent.yaml, SKILL.md, ciclo.json, listas de pastas).

Em Docker Desktop no Windows, a pasta do repositório chega ao contentor por uma
montagem lenta: ler um ficheiro custa ~7 ms e até um stat custa ~4,5 ms. O portal
lia e analisava os mesmos YAML mais de cem vezes em cada pedido.

Regras:
  - Um valor lido fica válido durante FLEET_CACHE_FICHEIROS segundos (omissão 10;
    0 desliga a cache). Passado esse tempo, um stat diz se o ficheiro mudou; se não
    mudou, reaproveita-se o que já estava lido e analisado.
  - Quem escreve definições neste processo chama limpar() (o portal limpa também
    em cada pedido que não seja GET). Uma alteração feita fora do processo (outro
    contentor, um editor no PC) vê-se ao fim de, no máximo, esse tempo.
  - YAML e JSON são devolvidos como cópias: quem os altera não estraga a cache.
"""

from __future__ import annotations

import copy
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

import yaml

_lock = threading.Lock()
_dados: dict[tuple, tuple[float, Any, Any]] = {}  # chave -> (expira, assinatura, valor)
_geracao = 0


def ttl() -> float:
    return float(os.environ.get("FLEET_CACHE_FICHEIROS", "10"))


def limpar() -> None:
    """Esquece tudo (chamar depois de escrever definições)."""
    global _geracao
    with _lock:
        _geracao += 1
        _dados.clear()


def _guardar(chave: tuple, geracao: int, assinatura: Any, valor: Any) -> None:
    with _lock:
        if geracao == _geracao:  # ninguém limpou a cache enquanto se lia
            _dados[chave] = (time.monotonic() + ttl(), assinatura, valor)


def _assinatura(path: Path) -> tuple[int, int]:
    st = path.stat()
    return st.st_mtime_ns, st.st_size


def _por_ficheiro(tipo: str, path: Path, ler: Callable[[Path], Any]) -> Any:
    if ttl() <= 0:
        return ler(path)
    chave = (tipo, str(path))
    geracao, entrada = _geracao, _dados.get(chave)
    if entrada and entrada[0] > time.monotonic():
        return entrada[2]
    assinatura = _assinatura(path)
    valor = entrada[2] if entrada and entrada[1] == assinatura else ler(path)
    _guardar(chave, geracao, assinatura, valor)
    return valor


def _texto(path: Path) -> str:
    # Como Path.read_text: as mudanças de linha ficam sempre \n.
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def ler_bytes(path: Path) -> bytes:
    return _por_ficheiro("bytes", path, Path.read_bytes)


def ler_texto(path: Path) -> str:
    return _por_ficheiro("texto", path, _texto)


def ler_yaml(path: Path) -> Any:
    return copy.deepcopy(_por_ficheiro("yaml", path, lambda p: yaml.safe_load(_texto(p))))


def ler_json(path: Path) -> Any:
    return copy.deepcopy(_por_ficheiro("json", path, lambda p: json.loads(_texto(p))))


def memo(chave: tuple, calcular: Callable[[], Any]) -> Any:
    """Valor calculado a partir do disco (ex.: a lista de agentes), guardado durante ttl()."""
    if ttl() <= 0:
        return calcular()
    chave = ("memo", *chave)
    geracao, entrada = _geracao, _dados.get(chave)
    if entrada and entrada[0] > time.monotonic():
        return copy.copy(entrada[2])
    valor = calcular()
    _guardar(chave, geracao, None, valor)
    return copy.copy(valor)
