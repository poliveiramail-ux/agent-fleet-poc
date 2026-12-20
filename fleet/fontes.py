"""Fontes de dados que os agentes podem usar sem saber ids nem URLs.

Ficam em fontes.yaml, na raiz. O agente criador mostra esta lista ao utilizador
("a Sheet de férias", "a base de conhecimento") e o agent.yaml guarda só o nome
da fonte. Os ids vêm do .env, por isso o ficheiro pode ir para o Git.

    fontes:
      ferias:
        tipo: sheet            # sheet | pasta_drive | gmail
        id: ${FERIAS_SHEET_ID}
        descricao: Dados de férias (separadores Colaboradores, Saldos, Pedidos, Feriados)
        dono: marcacao_ferias  # opcional: agente dono (ver fleet/recursos.py)
"""

from __future__ import annotations

import os
from dataclasses import dataclass

import yaml

from .paths import home

TIPOS_FONTE = {
    "sheet": "Google Sheet",
    "pasta_drive": "Pasta do Google Drive com documentos",
    "gmail": "Caixa de email (Gmail)",
}


@dataclass
class Fonte:
    nome: str
    tipo: str
    descricao: str
    id: str = ""
    dono: str = ""  # agente dono, quando fixado em fontes.yaml

    @property
    def configurada(self) -> bool:
        return self.tipo == "gmail" or (bool(self.id) and "${" not in self.id)

    def resumo(self) -> dict:
        return {
            "nome": self.nome,
            "tipo": self.tipo,
            "tipo_descricao": TIPOS_FONTE.get(self.tipo, self.tipo),
            "descricao": self.descricao,
            "configurada": self.configurada,
            **({"dono": self.dono} if self.dono else {}),
        }


def carregar_fontes() -> dict[str, Fonte]:
    path = home() / "fontes.yaml"
    if not path.is_file():
        return {}
    data = yaml.safe_load(os.path.expandvars(path.read_text(encoding="utf-8"))) or {}
    fontes: dict[str, Fonte] = {}
    for nome, cfg in (data.get("fontes") or {}).items():
        cfg = cfg or {}
        fontes[nome] = Fonte(
            nome=nome,
            tipo=cfg.get("tipo", ""),
            descricao=cfg.get("descricao", ""),
            id=str(cfg.get("id", "") or ""),
            dono=str(cfg.get("dono", "") or ""),
        )
    return fontes


def obter_fonte(nome: str, tipo: str | None = None) -> Fonte:
    fontes = carregar_fontes()
    if nome not in fontes:
        conhecidas = ", ".join(fontes) or "nenhuma"
        raise ValueError(f"Fonte de dados '{nome}' não existe em fontes.yaml (existem: {conhecidas})")
    fonte = fontes[nome]
    if tipo and fonte.tipo != tipo:
        raise ValueError(f"A fonte '{nome}' é do tipo {fonte.tipo}, mas esta ferramenta precisa de {tipo}")
    return fonte
