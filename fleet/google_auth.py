"""One-time OAuth consent for the HR Google account (Sheets, Drive, Gmail).

Usage:
    python -m fleet.google_auth --client-secret client_secret.json

Opens the browser; sign in with the HR account (pmai.demo.mail@gmail.com)
and accept all permissions (Sheets, Drive and Gmail). The token is kept in FLEET_GOOGLE_TOKEN (default:
~/.config/agent-fleet/google-token.json) and the agents use it from then on.
client_secret.json is a Desktop-type "OAuth client ID", created in the GCP console
of the Agentes-POC project. Neither file goes into Git.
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
    print(f"Token saved to {token}")


if __name__ == "__main__":
    main()
