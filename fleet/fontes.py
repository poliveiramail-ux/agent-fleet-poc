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
      caixa_rh:
        tipo: gmail
        area_rececao: Receção de pedidos  # opcional: área do agente de receção, que a plataforma cria (fleet/areas.py)
"""

from __future__ import annotations

import os
from dataclasses import dataclass

import yaml

from .paths import home

TIPOS_FONTE = {
    "sheet": "Google Sheet",
    "pasta_drive": "Google Drive folder with documents",
    "gmail": "Email inbox (Gmail)",
}


@dataclass
class Fonte:
    nome: str
    tipo: str
    descricao: str
    id: str = ""
    dono: str = ""  # agente dono, quando fixado em fontes.yaml
    area_rececao: str = ""  # numa caixa de email: a área do agente que a recebe e distribui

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
            area_rececao=str(cfg.get("area_rececao", "") or "").strip(),
        )
    return fontes


def obter_fonte(nome: str, tipo: str | None = None) -> Fonte:
    fontes = carregar_fontes()
    if nome not in fontes:
        conhecidas = ", ".join(fontes) or "nenhuma"
        raise ValueError(f"Data source '{nome}' does not exist in fontes.yaml (available: {conhecidas})")
    fonte = fontes[nome]
    if tipo and fonte.tipo != tipo:
        raise ValueError(f"The source '{nome}' is of type {fonte.tipo}, but this tool needs {tipo}")
    return fonte


def erro_de_acesso(nome: str) -> str:
    """Porque é que a plataforma não consegue abrir a fonte, ou "" se consegue. Só lê."""
    from . import google_workspace

    try:
        fonte = obter_fonte(nome)
        if not fonte.configurada:
            return "it has no id configured (the variable is missing from .env)"
        if fonte.tipo == "sheet":
            google_workspace.open_spreadsheet(fonte.id)
        elif fonte.tipo == "pasta_drive":
            google_workspace.drive_service().files().get(fileId=fonte.id, fields="id", supportsAllDrives=True).execute()
        elif fonte.tipo == "gmail":
            google_workspace.gmail_service().users().getProfile(userId="me").execute()
    except Exception as e:  # noqa: BLE001
        return (str(e) or type(e).__name__)[:200]
    return ""
