# Test with real credentials

Steps to get the platform talking to Gemini, Claude, the event-log Google Sheet and
Cloud Trace. Done once, on the developer's computer. Needs the
[Google Cloud CLI](https://cloud.google.com/sdk/docs/install) and Python 3.11 or later.

## 1. Code and environment

```bash
git clone https://github.com/poliveiramail-ux/agent-fleet-poc.git
cd agent-fleet-poc
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

## 2. GCP project and credentials

```bash
gcloud auth login
gcloud projects list                      # note the PROJECT_ID of Agentes-POC
gcloud config set project PROJECT_ID
gcloud auth application-default login     # credentials the agents use
gcloud auth application-default set-quota-project PROJECT_ID
gcloud services enable aiplatform.googleapis.com sheets.googleapis.com \
  cloudtrace.googleapis.com telemetry.googleapis.com
```

In `.env`, set `GOOGLE_CLOUD_PROJECT=PROJECT_ID` (the id, which can differ from the name
"Agentes-POC").

## 3. Claude in Model Garden

1. GCP console → Agent Platform → **Model Garden** → search for "Claude".
2. Open the model (for example Claude Sonnet 5.5) and click **Enable** / accept the terms.
3. Copy the model id shown on the page into `FLEET_CLAUDE_MODEL` in `.env`.
   If the page lists regions and `global` is not among them, set `FLEET_CLAUDE_LOCATION`
   to one of the listed regions.

Gemini doesn't need this step.

**Alternative: Claude through the Anthropic API.** If you have a key from
[console.anthropic.com](https://console.anthropic.com) (with credits), put it in `.env` as
`ANTHROPIC_API_KEY=...` (never in a chat or in Git) and use
`model: anthropic/claude-sonnet-5-5` in the agents. Check it with
`python scripts/verificar_ligacoes.py claude-api`. In that case, skip Model Garden and
leave `FLEET_CLAUDE_MODEL` commented out.

## 4. Process event-log Sheet

With the **pmai.demo.mail@gmail.com** account, in Google Drive:

1. Create (if it doesn't exist) the folder `RH-Agentes/Dados/` and, inside it, a Google
   Sheet called `Registo-Processos`.
2. Copy the Sheet id: the part of the URL between `/d/` and `/edit`.
3. In `.env`: `FLEET_EVENTS_BACKEND=sheet` and `FLEET_EVENTS_SHEET_ID=<id>`.

The headers are written automatically in the first row.

## 5. OAuth consent for the Gmail account

The Sheet is in a personal Gmail account, so the agents access it with that account's
consent (not with the service account).

1. GCP console → **Google Auth Platform** (OAuth consent screen):
   - type **External**, status **Testing**;
   - under **Audience / Test users**, add `pmai.demo.mail@gmail.com`.
2. **Clients** → **Create client** → type **Desktop app** → download the JSON and save it
   as `client_secret.json` at the repository root (it is in `.gitignore`).
3. Run:

   ```bash
   python -m fleet.google_auth --client-secret client_secret.json
   ```

   The browser opens: sign in with **pmai.demo.mail@gmail.com** and accept. The "unverified
   app" warning is normal in Testing mode (Advanced → Continue).

In Testing mode the token expires after 7 days; when writing to the Sheet starts failing,
repeat step 3.

## 6. Check

```bash
set -a; source .env; set +a
python scripts/verificar_ligacoes.py
```

It should show `OK` for credenciais, gemini, sheet and trace, and for whichever Claude you
configured (claude or claude-api). Each failure comes with the cause and what to do. To
repeat just one: `python scripts/verificar_ligacoes.py claude`.

## 7. Two real agents talking over A2A

```bash
python -m fleet.new agent agente_a
python -m fleet.new agent agente_b
```

In `agents/agente_b/agent.yaml`, change `server.port` to `8002` and the description to
something that tells it apart. Then, in three terminals (with `.env` loaded and
`FLEET_TRACE_EXPORTER=gcp`):

```bash
uvicorn registry.app:app --port 8000     # registry
python agents/agente_b/agent.py          # agent B, served over A2A
adk web --port 8080 --trace_to_cloud agents   # UI (8000 belongs to the registry)
```

At http://localhost:8080 pick `agente_a` and ask it "ask agente_b what time it is". Agent A
looks up B in the registry and calls it over A2A. The Sheet shows the rows of both agents
with the same process id, and Cloud Trace (Trace Explorer) shows a single trace with both.
These two agents are only for testing; delete their folders at the end.
