"""Acesso ao Google Workspace da conta do RH (Sheets, Drive, Gmail) com um só token OAuth.

A caixa e o Drive do RH são de uma conta Gmail pessoal (pmai.demo.mail@gmail.com),
por isso o acesso é com o consentimento dessa conta, dado uma vez com:

    python -m fleet.google_auth --client-secret client_secret.json

O token fica em FLEET_GOOGLE_TOKEN (omissão: ~/.config/agent-fleet/google-token.json)
e serve a todos os agentes e skills. Se faltar uma permissão (por exemplo, o token
foi criado antes de a plataforma usar o Gmail), as funções daqui dizem para repetir
esse comando.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/gmail.modify",
]
SCOPE_SHEETS, SCOPE_DRIVE, SCOPE_GMAIL = GOOGLE_SCOPES
DEFAULT_TOKEN = Path.home() / ".config" / "agent-fleet" / "google-token.json"
REAUTH_HINT = "Corra: python -m fleet.google_auth --client-secret client_secret.json"


def token_path() -> Path:
    return Path(os.environ.get("FLEET_GOOGLE_TOKEN", DEFAULT_TOKEN)).expanduser()


def google_credentials(*needed: str):
    """Credenciais OAuth da conta do RH, renovadas se for preciso."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    path = token_path()
    if not path.is_file():
        raise RuntimeError(f"Token OAuth em falta ({path}). {REAUTH_HINT}")
    # Sem pedir scopes: usa os que foram concedidos, para a renovação não falhar.
    creds = Credentials.from_authorized_user_file(str(path))
    missing = [s for s in needed if s not in (creds.scopes or [])]
    if missing:
        raise RuntimeError(
            f"O token OAuth não tem permissão para {', '.join(missing)}. {REAUTH_HINT}"
        )
    if not creds.valid:
        if not creds.refresh_token:
            raise RuntimeError(f"Token OAuth expirado. {REAUTH_HINT}")
        try:
            creds.refresh(Request())
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(
                f"Não foi possível renovar o token OAuth ({e}). Em modo Testing ele "
                f"expira ao fim de 7 dias. {REAUTH_HINT}"
            ) from e
        path.write_text(creds.to_json(), encoding="utf-8")
    return creds


def open_spreadsheet(sheet_id: str):
    """Abre uma Google Sheet (gspread) pelo id que aparece no URL."""
    import gspread

    return gspread.authorize(google_credentials(SCOPE_SHEETS)).open_by_key(sheet_id)


@lru_cache(maxsize=1)
def gmail_service():
    from googleapiclient.discovery import build

    return build("gmail", "v1", credentials=google_credentials(SCOPE_GMAIL), cache_discovery=False)


@lru_cache(maxsize=1)
def drive_service():
    from googleapiclient.discovery import build

    return build("drive", "v3", credentials=google_credentials(SCOPE_DRIVE), cache_discovery=False)
