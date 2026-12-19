"""Consentimento OAuth, feito uma vez, para a conta Google do RH (Sheets, Drive, Gmail).

Uso:
    python -m fleet.google_auth --client-secret client_secret.json

Abre o browser; inicie sessão com a conta do RH (pmai.demo.mail@gmail.com)
e aceite todas as permissões (Sheets, Drive e Gmail). O token fica em FLEET_GOOGLE_TOKEN (omissão:
~/.config/agent-fleet/google-token.json) e é usado pelos agentes a partir daí.
O client_secret.json é um "OAuth client ID" do tipo Desktop, criado na consola GCP
do projeto Agentes-POC. Nenhum destes ficheiros vai para o Git.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from .google_workspace import DEFAULT_TOKEN, GOOGLE_SCOPES


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--client-secret", required=True, help="client_secret.json (Desktop)")
    parser.add_argument(
        "--token", default=os.environ.get("FLEET_GOOGLE_TOKEN", str(DEFAULT_TOKEN))
    )
    args = parser.parse_args()

    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(args.client_secret, GOOGLE_SCOPES)
    creds = flow.run_local_server(port=0)
    token = Path(args.token).expanduser()
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text(creds.to_json(), encoding="utf-8")
    token.chmod(0o600)
    print(f"Token guardado em {token}")


if __name__ == "__main__":
    main()
