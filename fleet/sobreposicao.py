"""Procura agentes e skills existentes que se sobrepõem a um novo (ou o podem contradizer).

O cálculo aqui é por palavras em comum: encontra os candidatos e devolve as
instruções deles. Quem decide se há mesmo sobreposição ou contradição é o agente
criador (o modelo), que lê essas instruções e explica o resultado à pessoa.
"""

from __future__ import annotations

from typing import Any

from . import ciclo
from .texto import tokens

# A partir desta semelhança, o criador tem de analisar e explicar antes de gravar.
LIMIAR = 6


def _texto(c: ciclo.Componente) -> tuple[str, str, str]:
    """(nome + capacidades, descrição, instruções) de um agente ou skill."""
    d = c.definicao()
    if c.tipo == ciclo.AGENTE:
        caps = " ".join(d.get("capabilities") or [])
        return f"{c.nome.replace('_', ' ')} {caps}", str(d.get("description", "")), str(d.get("instruction", ""))
    meta = d.get("metadata") or {}
    caps = " ".join(meta.get("tags") or [])
    return f"{c.nome.replace('-', ' ')} {caps}", str(d.get("description", "")), str(d.get("instrucoes", ""))


def candidatos(
    descricao: str,
    instrucoes: str = "",
    capacidades: list[str] | None = None,
    excluir: tuple[str, str] | None = None,
    agente_alvo: str | None = None,
    limite: int = 5,
) -> list[dict[str, Any]]:
    """Agentes e skills parecidos com o novo, do mais para o menos parecido.

    agente_alvo: numa skill, o agente que a aprende; as instruções e as outras skills
    desse agente entram sempre, porque é aí que uma contradição faria estragos.
    """
    q_forte = tokens(f"{descricao} {' '.join(capacidades or [])}")
    q_fraco = tokens(instrucoes)
    out = []
    for c in ciclo.listar():
        if excluir and (c.tipo, c.nome) == excluir:
            continue
        if c.estado() == ciclo.RETIRADO:
            continue
        try:
            nome_caps, desc, instr = _texto(c)
        except Exception:  # noqa: BLE001
            continue
        alvos = tokens(nome_caps) | tokens(desc)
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
