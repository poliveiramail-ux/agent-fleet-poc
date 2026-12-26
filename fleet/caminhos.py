"""Caminhos descobertos: que agente ajudou, da última vez, com cada assunto.

Regra (Pedro, 2026-12-22): os agentes procuram sempre quem os ajude no momento do
pedido (find_agents). Só depois de um pedido concreto descobrir um caminho, e de o
outro agente ter respondido, é que a referência fica guardada; nos pedidos seguintes
é usada logo, sem pesquisar. Nada é guardado na criação do agente.

Exceção (Pedro, 2026-12-22): os agentes criados num processo já nascem com referências aos
agentes dos passos seguintes, como se os tivessem descoberto num pedido (nascer()). Podem
apontar para um especialista de outra área, sem autorização própria. Nada mais os distingue.

A referência deixa de valer, e o agente volta a pesquisar, quando:
  - o agente referenciado já não está no registo (apagado, retirado);
  - deixou de ser visível para quem chama (mudou de área);
  - mudou o que sabe fazer (descrição, capacidades ou skills do cartão);
  - a chamada falhou;
  - ele próprio diz que o assunto não é dele (ferramenta forget_agent).
O dono pode, em Relations, guardar um caminho como preferencial: resiste a uma falha
passageira e a mudanças no cartão, mas não ao desaparecimento do agente. Ou pode dizer
que não se guarde: esse agente é sempre pesquisado. A decisão fica no ciclo.json de
quem chama; não bloqueia nenhum pedido.

Ficheiros: caminhos/<fase>/<agente>.json. Os testes não passam para produção: lá, o
primeiro pedido real é que descobre o caminho. Cada fase é escrita só pelo processo
que a corre (teste: portal; produção: executor), menos as
referências de nascença, que o portal escreve quando o processo entra em produção. Com várias réplicas do executor vale
a última escrita: no pior caso perde-se uma referência e pesquisa-se outra vez.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

from . import cache_ficheiros, ciclo
from .paths import home

logger = logging.getLogger(__name__)

PREFERENCIAL, NAO_GUARDAR = "preferencial", "nao"
FASES = ("teste", "producao")
MAX_TEMAS = 8
MAX_REFERENCIAS = 20  # as mais recentes; mais do que isto só enche o prompt

_lock = threading.Lock()


def _ficheiro(agente: str, fase: str) -> Path:
    return home() / "caminhos" / fase / f"{agente}.json"


def _ler(agente: str, fase: str) -> dict[str, dict[str, Any]]:
    try:
        dados = cache_ficheiros.ler_json(_ficheiro(agente, fase))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        logger.warning("Saved paths of %s are unreadable (%s): it will search again", agente, e)
        return {}
    return dados if isinstance(dados, dict) else {}


def _ler_do_disco(path: Path) -> dict[str, dict[str, Any]]:
    try:
        dados = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


def _gravar(path: Path, dados: dict[str, dict[str, Any]]) -> None:
    """Uma falha a gravar nunca estraga o pedido: só se perde o atalho."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        logger.warning("Could not save %s: %s", path, e)
    cache_ficheiros.limpar()


def assinatura(card: dict[str, Any]) -> str:
    """Muda quando muda o que o agente sabe fazer (não com o endereço nem com a versão)."""
    base = [
        card.get("description", ""),
        sorted(
            [s.get("name", ""), s.get("description", ""), sorted(s.get("tags") or [])]
            for s in card.get("skills") or []
        ),
    ]
    return hashlib.sha256(json.dumps(base, ensure_ascii=False).encode()).hexdigest()[:12]


def decisoes(agente: str) -> dict[str, dict[str, Any]]:
    """O que o dono de `agente` decidiu sobre cada caminho dele."""
    try:
        return ciclo.Componente(ciclo.AGENTE, agente).ler_ciclo().get("caminhos") or {}
    except (OSError, ValueError):
        return {}


def referencias(agente: str, fase: str) -> list[dict[str, Any]]:
    """Caminhos que `agente` pode usar sem pesquisar: preferenciais primeiro, depois os mais recentes."""
    guardados = _ler(agente, fase)
    if not guardados:
        return []
    dec = decisoes(agente)
    out = []
    for nome, g in guardados.items():
        d = (dec.get(nome) or {}).get("decisao", "")
        if d != NAO_GUARDAR:
            out.append({**g, "agente": nome, "preferencial": d == PREFERENCIAL})
    out.sort(key=lambda r: r.get("em", ""), reverse=True)
    out.sort(key=lambda r: not r["preferencial"])
    return out[:MAX_REFERENCIAS]


def referencia(agente: str, fase: str, alvo: str) -> dict[str, Any] | None:
    return next((r for r in referencias(agente, fase) if r["agente"] == alvo), None)


def guardar(agente: str, fase: str, alvo: str, tema: str, card: dict[str, Any], processo: str = "") -> bool:
    """Guarda um caminho que um pedido acabou de descobrir. Devolve True se é novo."""
    if (decisoes(agente).get(alvo) or {}).get("decisao") == NAO_GUARDAR:
        return False
    tema = " ".join(tema.lower().split())
    with _lock:
        path = _ficheiro(agente, fase)
        dados = _ler_do_disco(path)
        antes = dados.get(alvo)
        temas = [t for t in (antes or {}).get("temas", []) if t != tema]
        novo = {
            "temas": [*temas, tema][-MAX_TEMAS:],
            "descricao": str(card.get("description", ""))[:300],
            "assinatura": assinatura(card),
            "em": (antes or {}).get("em") or ciclo.agora(),
            "processo": (antes or {}).get("processo") or processo,
            **({"nasceu_com": antes["nasceu_com"]} if (antes or {}).get("nasceu_com") else {}),
        }
        if antes is None or {**novo, "temas": sorted(novo["temas"])} != {**antes, "temas": sorted(antes.get("temas", []))}:
            dados[alvo] = novo
            _gravar(path, dados)
    return antes is None


def nascer(agente: str, fase: str, processo: str, referencias_: dict[str, list[str]]) -> None:
    """Põe as referências com que um agente nasce num processo: {agente: o que faz nesse processo}.

    Substitui as que o mesmo processo lhe tinha dado; não mexe nas que ele descobriu.
    """
    with _lock:
        path = _ficheiro(agente, fase)
        dados = {n: g for n, g in _ler_do_disco(path).items() if g.get("nasceu_com") != processo}
        for alvo, temas in referencias_.items():
            dados.setdefault(alvo, {
                "temas": temas[:MAX_TEMAS], "descricao": "", "assinatura": "", "em": ciclo.agora(),
                "processo": "", "nasceu_com": processo,
            })
        _gravar(path, dados)


def confirmar(agente: str, fase: str, alvo: str, card: dict[str, Any]) -> None:
    """Na primeira resposta, uma referência de nascença fica com o cartão do outro agente, como as descobertas."""
    with _lock:
        path = _ficheiro(agente, fase)
        dados = _ler_do_disco(path)
        if alvo in dados and not dados[alvo].get("assinatura"):
            dados[alvo].update(assinatura=assinatura(card), descricao=str(card.get("description", ""))[:300])
            _gravar(path, dados)


def esquecer(agente: str, fase: str, alvo: str) -> bool:
    with _lock:
        path = _ficheiro(agente, fase)
        dados = _ler_do_disco(path)
        if alvo not in dados:
            return False
        del dados[alvo]
        _gravar(path, dados)
    return True


def instrucao(agente: str, fase: str, so_a_lista: bool = False) -> str:
    """Texto a juntar às instruções em cada pedido (vazio se ainda não há caminhos).

    so_a_lista: o que fazer com ela já está na definição do agente (fleet/regras.py). Vai só o que o cartão de cada um diz: os temas
        são palavras de pedidos de outras pessoas, e o agente tomava-os por coisas ditas nesta conversa."""
    refs = referencias(agente, fase)
    if not refs:
        return ""
    linhas = [
        f"- {r['agente']}{' (preferred)' if r['preferencial'] else ''}: {r.get('descricao', '')} "
        f"[{'does in the same process' if r.get('nasceu_com') else 'helped with'}: {', '.join(r.get('temas') or [])}]"
        for r in refs
    ]
    if so_a_lista:
        return "Agents that helped you before, in other requests:\n" + "\n".join(
            f"- {r['agente']}{' (preferred)' if r['preferencial'] else ''}: {r.get('descricao') or ', '.join(r.get('temas') or [])}" for r in refs)
    do_processo = (
        "The ones in the same process as you: ask them for help or information, but never to start their step. "
        "The platform passes each step on.\n" if any(r.get("nasceu_com") for r in refs) else ""
    )
    return (
        "Agents you already know:\n" + "\n".join(linhas) + "\n" + do_processo +
        "If a request needs one of these subjects, even in part, don't decline it as outside your job: call that agent directly with call_agent, without "
        "find_agents. For any other subject, search with find_agents. If one of them fails, search again. "
        "If it answers that the subject is not its job, use forget_agent on it and search again."
    )


def para_portal(agente: str) -> list[dict[str, Any]]:
    """Caminhos de um agente, nas duas fases, com a decisão do dono."""
    dec = decisoes(agente)
    por_alvo: dict[str, dict[str, Any]] = {}
    for fase in FASES:
        for nome, g in _ler(agente, fase).items():
            x = por_alvo.setdefault(nome, {"para": nome, "temas": [], "fases": []})
            x["temas"] = list(dict.fromkeys([*x["temas"], *(g.get("temas") or [])]))
            x["fases"].append(fase)
    for nome in dec:
        por_alvo.setdefault(nome, {"para": nome, "temas": [], "fases": []})
    return [
        {**x, "decisao": (dec.get(n) or {}).get("decisao", ""), "por": (dec.get(n) or {}).get("por", "")}
        for n, x in sorted(por_alvo.items())
    ]
