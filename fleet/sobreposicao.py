"""Procura agentes e skills existentes que se sobrepõem a um novo (ou o podem contradizer).

O cálculo aqui é por palavras em comum: encontra os candidatos e devolve as
instruções deles. Quem decide se há mesmo sobreposição ou contradição é o agente
criador (o modelo), que lê essas instruções e explica o resultado à pessoa.
"""

from __future__ import annotations

from typing import Any

from . import cartoes, ciclo
from .texto import tokens

# A partir desta semelhança, o criador tem de analisar e explicar antes de gravar.
LIMIAR = 6


def _texto(c: ciclo.Componente, cartao: dict[str, Any] | None) -> tuple[set[str], str, str]:
    """(palavras do que faz, descrição, instruções) de um agente ou skill. O nome não conta.

    O que um agente faz é o que diz o cartão A2A. As instruções não estão no cartão: vêm da
    definição, porque é nelas que se vê uma contradição.
    """
    d = c.definicao()
    if c.tipo == ciclo.AGENTE and cartao:
        return cartoes.palavras(cartao), cartao["descricao"], str(d.get("instruction", ""))
    caps = d.get("capabilities") if c.tipo == ciclo.AGENTE else (d.get("metadata") or {}).get("tags")
    desc = str(d.get("description", ""))
    return tokens(f"{' '.join(caps or [])} {desc}"), desc, str(d.get("instruction") or d.get("instrucoes") or "")


def candidatos(
    descricao: str,
    instrucoes: str = "",
    capacidades: list[str] | None = None,
    excluir: tuple[str, str] | None = None,
    agente_alvo: str | None = None,
    limite: int = 5,
    existentes: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Agentes e skills parecidos com o novo, do mais para o menos parecido.

    agente_alvo: numa skill, o agente que a aprende; as instruções e as outras skills
    desse agente entram sempre, porque é aí que uma contradição faria estragos.
    existentes: os cartões A2A dos agentes (omissão: os que publicariam, sem ir ao registo).
    """
    por_nome = {k["nome"]: k for k in (cartoes.gerados() if existentes is None else existentes)}
    q_forte = tokens(f"{descricao} {' '.join(capacidades or [])}")
    q_fraco = tokens(instrucoes)
    out = []
    for c in ciclo.listar():
        if excluir and (c.tipo, c.nome) == excluir:
            continue
        if c.estado() == ciclo.RETIRADO:
            continue
        try:
            alvos, desc, instr = _texto(c, por_nome.get(c.nome))
        except Exception:  # noqa: BLE001
            continue
        score = 2 * len(q_forte & alvos) + len(q_fraco & alvos) + len((q_forte | q_fraco) & tokens(instr)) // 2
        relacionado = bool(agente_alvo) and (
            (c.tipo == ciclo.AGENTE and c.nome == agente_alvo)
            or (c.tipo == ciclo.SKILL and agente_alvo in c.agentes_alvo)
        )
        if score or relacionado:
            out.append({
                "tipo": c.tipo,
                "nome": c.nome,
                "estado": c.estado(),
                "descricao": desc,
                "instrucoes": instr[:1500],
                "semelhanca": score,
                "palavras_em_comum": sorted((q_forte | q_fraco) & (alvos | tokens(instr)))[:15],
                "do_mesmo_agente": relacionado,
            })
    out.sort(key=lambda r: (r["do_mesmo_agente"], r["semelhanca"]), reverse=True)
    return out[:limite]


def precisa_de_analise(cands: list[dict[str, Any]]) -> bool:
    return any(c["semelhanca"] >= LIMIAR or c["do_mesmo_agente"] for c in cands)
