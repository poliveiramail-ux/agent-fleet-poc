"""De quem são os dados que um agente pode mostrar: só os de quem faz o pedido (Pedro, 2026-12-25).

Nem o responsável de uma pessoa vê os dados dela, a não ser num agente que o declare (dados_de_outros: equipa, no
agent.yaml, que se testa e aprova como o resto) e só os de quem depende diretamente de quem pede.

Quem decide é a plataforma, nas ferramentas das Sheets, e não o modelo: as linhas de outras pessoas nem lhe chegam.
Vale o que declara o agente que tem os dados: outro agente que lhe peça ajuda não alarga o que ele mostra.

- Quem pede é o email que segue nos metadados A2A (PESSOA_KEY), escreva a pessoa o que escrever no pedido.
- De quem é uma linha: a coluna de email do separador que não é a do responsável.
- Quem é o responsável: a coluna do responsável (ex.: responsavel_email), em qualquer separador da mesma Sheet.
  Sem essa coluna, cada pessoa só vê o que é seu.
- Quem não pode ver uma linha também não a muda, nem acrescenta outra sobre essa pessoa.

Um passo de um processo lê com a mesma regra, mas pode escrever sobre outra pessoa (a admissão de alguém, por exemplo):
os passos foram aprovados pelas áreas, e escrever não mostra os dados que já lá estão.

Não se aplica a um teste que não diz quem pede. Um pedido real que não o diga não vê dados de ninguém.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from .identidade import coluna_de_email, colunas_de_nome, email_de, palavras, tem_pessoa
from .process import PASSO_KEY, PESSOA_KEY, SIMULAR_KEY

_RESPONSAVEL = {"responsavel", "chefe", "chefia", "gestor", "gestora", "manager", "supervisor", "supervisora", "superior",
                "diretor", "diretora", "lider", "boss"}
_DA_PESSOA = {"email", "mail", "trabalho", "work", "empresa", "profissional", "address", "endereco"}

EQUIPA = "equipa"  # o valor de dados_de_outros que abre a exceção (fleet/config.py)
# O que a exceção acrescenta à descrição do agente no cartão A2A.
NO_CARTAO = "It does this for whoever asks and, if they manage people, also for those who report directly to them."


def de_quem(dados_de_outros: str) -> str:
    """De quem são os dados que um agente com esta definição mostra, para o portal e para o criador."""
    return ("The person's own and, for a manager, those of the people who report directly to them." if dados_de_outros == EQUIPA
            else "Only the data of whoever asks, not even to their manager.")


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
    """O que o pedido atual pode ver e mudar numa Sheet."""

    quem: str
    livre: bool
    responsaveis: Callable[[], dict[str, set[str]]] = field(repr=False)
    equipa: bool = False  # o agente declara que também mostra os dados de quem depende diretamente de quem pede
    passo: bool = False

    @property
    def _de_quem(self) -> str:
        return ("a person's data is only shown to that person and to whoever they report directly to" if self.equipa
                else "this agent only shows a person's data to that person, not even to their manager")

    def ve(self, pessoa: Any) -> bool:
        if self.livre:
            return True
        dono = email_de(pessoa)
        return bool(self.quem and dono) and (
            dono == self.quem or (self.equipa and self.quem in self.responsaveis().get(dono, ())))

    def recusa(self) -> str:
        if not self.quem:
            return f"Nothing was done: this request doesn't say who is asking, and {self._de_quem}. Say so in your answer."
        return (f"Not allowed: {self.quem} is asking, and {self._de_quem}. Say that you can't show or change it. Don't say if there "
                "is data about the other person, don't use the data of whoever asks instead, and don't suggest giving another email.")

    def aviso(self) -> str:
        quais = "their own" + (" and those of the people who report directly to them" if self.equipa else "")
        return (f"Only the rows this person may see are here: {quais}. Rows of other people were left out, so don't draw "
                "conclusions, totals or comparisons about anybody else from what is missing.")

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
        return [r for r in linhas if self.ve(r.get(dono))], self.aviso()

    def erro_ao_escrever(self, cabecalho: list[str], linha: dict[str, Any] | None, valores: dict[str, Any]) -> str:
        """Porque é que não se pode mudar a linha (None: uma nova) com estes valores, ou "".

        Não se muda a linha que não se pode ver, nem se escreve uma sobre outra pessoa: um pedido em nome dela, por
        exemplo, ou quem é o responsável dela, para a passar a ver."""
        dono = coluna_do_dono(cabecalho)
        if self.livre or self.passo or not dono:
            return ""
        if linha is not None and not self.ve(linha.get(dono)):
            return self.recusa()
        pessoa = valores.get(dono)
        if pessoa and not self.ve(pessoa):
            return self.recusa()
        if not pessoa and linha is None and any(_emails(v) for c, v in valores.items() if coluna_do_responsavel(c)):
            return f"Nothing was written: fill in '{dono}' with the email of the person this row is about."
        return ""


def do_pedido(estado: Any, em_teste: bool, responsaveis: Callable[[], dict[str, set[str]]], equipa: bool = False) -> Acesso:
    """estado: o da sessão do agente, onde a plataforma põe estes metadados em cada pedido (fleet/builder.py)."""
    quem = email_de(estado.get(PESSOA_KEY))
    teste = em_teste or bool(estado.get(SIMULAR_KEY))
    return Acesso(quem, teste and not quem, responsaveis, equipa, bool(estado.get(PASSO_KEY)))
