"""Dono único de cada recurso partilhado (Sheet, pasta do Drive, caixa de email...).

Regra: cada recurso tem UM agente dono. Os outros agentes não lhe mexem diretamente:
pedem ao dono, que descobrem por pesquisa no momento do pedido (find_agents, call_agent).
Conhecimento puro (instruções, regras) reutiliza-se como skill do dono. Se o recurso
também é uma porta de entrada (ex.: a caixa de email com o gatilho email_novo), só o
dono a vigia, e é ele que encaminha o que lá chega.

Quem é o dono:
  1. o `dono` escrito em fontes.yaml, se houver;
  2. senão, numa caixa de email, o agente de receção dela (fleet/areas.py), desde que já esteja
     em produção: enquanto não for aprovado, o dono anterior continua a vigiá-la;
  3. senão, o primeiro agente (não retirado) que passou a usar o recurso: os que
     estão em produção primeiro, depois pela data em que foram criados.
Um agente novo que precise de um recurso sem dono passa a ser o dono dele.
"""

from __future__ import annotations

from typing import Any

from . import areas, catalogo, ciclo
from .fontes import carregar_fontes


def _fontes_do_agente(c: ciclo.Componente) -> set[str]:
    try:
        usadas = catalogo.fontes_usadas(c.ferramentas)
        if any(g.get("tipo") == "email_novo" for g in c.definicao().get("gatilhos") or []):
            usadas |= {f.nome for f in catalogo._fontes_gmail()}
        return usadas
    except Exception:  # noqa: BLE001
        return set()


def _criado_em(c: ciclo.Componente) -> str:
    hist = c.ler_ciclo().get("historico") or []
    return hist[0]["em"] if hist else "9999"


def dono_da_fonte(fonte: str, excluir: str = "") -> str:
    """Nome do agente dono da fonte, ou "" se ainda não tem dono."""
    f = carregar_fontes().get(fonte)
    if f and f.dono:
        return f.dono
    candidatos = [
        c for c in ciclo.listar(ciclo.AGENTE)
        if c.nome != excluir and c.estado() != ciclo.RETIRADO and fonte in _fontes_do_agente(c)
    ]
    candidatos.sort(key=lambda c: (not c.em_producao, not areas.e_rececao(c), _criado_em(c)))
    return candidatos[0].nome if candidatos else ""


def donos() -> list[dict[str, Any]]:
    """Todas as fontes de dados com o respetivo dono (para o criador)."""
    out = []
    for nome, f in carregar_fontes().items():
        dono = dono_da_fonte(nome)
        out.append({**f.resumo(), "dono": dono or "(no owner: the next agent that uses it becomes the owner)"})
    return out


def verificar(nome: str, ferramentas: list[dict[str, Any]], gatilho_email: bool) -> tuple[list[str], list[str]]:
    """Recursos que um agente quer usar diretamente. Devolve (erros, recursos de que fica dono)."""
    erros: list[str] = []
    proprios: list[str] = []
    usadas = catalogo.fontes_usadas(ferramentas)
    if gatilho_email:
        usadas |= {f.nome for f in catalogo._fontes_gmail()}
    for fonte in sorted(usadas):
        dono = dono_da_fonte(fonte, excluir=nome)
        if not dono or dono == nome:
            proprios.append(fonte)
            continue
        tipo = carregar_fontes().get(fonte)
        if gatilho_email and tipo and tipo.tipo == "gmail":
            erros.append(
                f"The inbox '{fonte}' is already watched by agent {dono}, which routes what arrives there. "
                f"Don't add another trigger: {dono} passes on the requests that belong to this agent."
            )
        else:
            erros.append(
                f"The source '{fonte}' belongs to agent {dono}. Don't touch it directly: remove the tools "
                "for that source, and say in the instructions which information or action to ask other agents "
                f"for, by subject and without naming an agent: it finds the owner by searching. If only the knowledge is needed (rules, instructions), teach it a skill of {dono}."
            )
    return erros, proprios
