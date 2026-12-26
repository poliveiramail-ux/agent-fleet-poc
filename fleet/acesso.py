"""Quem pode ver os dados de uma pessoa: só ela e o responsável dela (Pedro, 2026-12-24).

Quem decide é a plataforma, nas ferramentas das Sheets, e não o agente: as linhas de outras pessoas nem lhe chegam.

- Quem pede é o email que segue nos metadados A2A (PESSOA_KEY), escreva a pessoa o que escrever no pedido.
- De quem é uma linha: a coluna de email do separador que não é a do responsável.
- Quem é o responsável: a coluna do responsável (ex.: responsavel_email), em qualquer separador da mesma Sheet.
  Sem essa coluna, cada pessoa só vê o que é seu.

Não se aplica:
- a um passo de um processo: trata muitas vezes dos dados de outra pessoa (a admissão de alguém, por exemplo), e os
  passos do processo foram aprovados pelas áreas;
- a um teste que não diz quem pede. Um pedido real que não o diga não vê dados de ninguém.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from .identidade import coluna_de_email, colunas_de_nome, email_de, palavras, tem_pessoa
from .process import CONSULTA_KEY, PASSO_KEY, PESSOA_KEY, SIMULAR_KEY, orienta

_RESPONSAVEL = {"responsavel", "chefe", "chefia", "gestor", "gestora", "manager", "supervisor", "supervisora", "superior",
                "diretor", "diretora", "lider", "boss"}
_DA_PESSOA = {"email", "mail", "trabalho", "work", "empresa", "profissional", "address", "endereco"}

AVISO = ("Only the rows this person may see are here: their own and those of the people they are the manager of. Rows of "
         "other people were left out.")
AVISO_ORIENTA = "Don't draw conclusions about anybody else from what is missing."


def coluna_do_responsavel(coluna: str) -> bool:
    return bool(_RESPONSAVEL & set(palavras(coluna)))


def coluna_do_dono(cabecalho: list[str]) -> str:
    """A coluna que diz de que pessoa é cada linha, ou "" se o separador não tem dados de pessoas."""
    emails = [c for c in cabecalho if coluna_de_email(c) and not coluna_do_responsavel(c)]
    simples = [c for c in emails if tem_pessoa(c) or set(palavras(c)) <= _DA_PESSOA]
    # Sem coluna de email não se sabe de quem é a linha, a não ser que esta tenha emails.
    pessoas = [c for c in cabecalho if tem_pessoa(c) and not coluna_do_responsavel(c)]
    return next(iter([*simples, *emails, *colunas_de_nome(pessoas), *pessoas]), "")


def _emails(valor: Any) -> set[str]:
    return {e for parte in re.split(r"[;,\n]", str(valor or "")) if (e := email_de(parte))}


def responsaveis_em(linhas: list[dict[str, Any]]) -> dict[str, set[str]]:
    """Email da pessoa -> emails dos responsáveis, num separador que tenha as duas colunas."""
    cabecalho = list(linhas[0]) if linhas else []
    dono, chefes = coluna_do_dono(cabecalho), [c for c in cabecalho if coluna_do_responsavel(c)]
    out: dict[str, set[str]] = {}
    if dono and chefes:
        for r in linhas:
            if pessoa := email_de(r.get(dono)):
                out.setdefault(pessoa, set()).update(*(_emails(r.get(c)) for c in chefes))
    return out


@dataclass
class Acesso:
    """O que o pedido atual pode ver numa Sheet."""

    quem: str
    livre: bool
    responsaveis: Callable[[], dict[str, set[str]]] = field(repr=False)
    estado: Any = field(default_factory=dict, repr=False)

    def ve(self, pessoa: Any) -> bool:
        if self.livre:
            return True
        dono = email_de(pessoa)
        return bool(self.quem and dono) and (dono == self.quem or self.quem in self.responsaveis().get(dono, ()))

    def recusa(self) -> str:
        if not self.quem:
            return ("Nothing was read: this request doesn't say who is asking, and a person's data is only shown to that "
                    "person and their manager." + orienta(self.estado, "Say so in your answer."))
        return (f"Not allowed: {self.quem} is asking, and a person's data is only for that person and their manager."
                + orienta(self.estado, "Say so in your answer. Don't say if there is data about the other person, and don't suggest giving another email."))

    def erro_ao_ler(self, cabecalho: list[str], coluna: str, valor: Any) -> str:
        """Porque é que não se pode ler este separador com este filtro, ou ""."""
        dono = coluna_do_dono(cabecalho)
        if self.livre or not dono:
            return ""
        if not self.quem or (coluna == dono and not self.ve(valor)):
            return self.recusa()
        return ""

    def filtrar(self, linhas: list[dict[str, Any]], cabecalho: list[str]) -> tuple[list[dict[str, Any]], str]:
        """As linhas que este pedido pode ver e, se foi preciso escolher, o aviso para o agente."""
        dono = coluna_do_dono(cabecalho)
        if self.livre or not dono:
            return linhas, ""
        return [r for r in linhas if self.ve(r.get(dono))], AVISO + orienta(self.estado, AVISO_ORIENTA)

    def erro_ao_escrever(self, cabecalho: list[str], linha: dict[str, Any] | None, valores: dict[str, Any]) -> str:
        """Porque é que não se pode mudar a linha (None: uma nova) com estes valores, ou "".

        Não se muda a linha que não se pode ver, nem alguém se põe como responsável de outra pessoa para a ver."""
        dono = coluna_do_dono(cabecalho)
        if self.livre or not dono:
            return ""
        if linha is not None and not self.ve(linha.get(dono)):
            return self.recusa()
        pessoa = valores.get(dono, (linha or {}).get(dono))
        if email_de(pessoa) != self.quem and not self.ve(pessoa) and any(
                _emails(v) for c, v in valores.items() if coluna_do_responsavel(c)):
            return "Nothing was written: only that person's current manager, or a process, can say who the manager is." + orienta(self.estado, "Say so in your answer.")
        return ""


def do_pedido(estado: Any, em_teste: bool, responsaveis: Callable[[], dict[str, set[str]]]) -> Acesso:
    """estado: o da sessão do agente, onde a plataforma põe estes metadados em cada pedido (fleet/builder.py)."""
    quem = email_de(estado.get(PESSOA_KEY))
    teste = em_teste or bool(estado.get(SIMULAR_KEY))
    livre = bool(estado.get(PASSO_KEY) or estado.get(CONSULTA_KEY)) or (teste and not quem)
    return Acesso(quem, livre, responsaveis, estado)
