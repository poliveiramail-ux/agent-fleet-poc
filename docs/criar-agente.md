# How to create an agent

An agent is an autonomous service: it has a name and an A2A Agent Card, registers in the
central registry and can be called by other agents. Each agent is a folder in `agents/`
with three files:

| File | What for |
|---|---|
| `agent.yaml` | name, description, model, instructions, capabilities, skills, tools, port |
| `tools.py` | the agent's own tools (Python functions) |
| `agent.py` | entry point; normally left untouched |

Everything else (Agent Card, self-registration, tracing, process id, event log) comes
from the shared library `fleet/`, the same for every agent.

## 1. Create the folder from the template

```bash
python -m fleet.new agent pedidos_ferias
```

Creates `agents/pedidos_ferias/`, with the name already filled in. Agent names use `_`
(not hyphens), because ADK requires Python identifiers.

## 2. Edit `agent.yaml`

- **description**: what the agent does. Other agents read this to decide whether to call
  it; be specific.
- **model**:
  - `gemini-3.5-flash` (Gemini), through Gemini Enterprise Agent Platform (formerly Vertex AI);
  - `claude-sonnet-5-5`, Claude through the same platform's Model Garden (needs quota in
    the Agentes-POC project);
  - `anthropic/claude-sonnet-5-5`, Claude through the Anthropic API, with the key in
    `ANTHROPIC_API_KEY` in `.env`. It is billed to the Anthropic account, not to GCP.
- **raciocinio** (optional): `minimal`, `low`, `medium`, `high` or `auto`. By default main agents use
  `minimal` (`medium` with Claude) and specialists `low` (`FLEET_RACIOCINIO_ENCAMINHAR` and `FLEET_RACIOCINIO` in `.env`). With
  Claude (4.6 or later) it sets the effort, which starts at `low`.
- **instruction**: the system instructions.
- **capabilities**: keywords by which the agent is found in the registry
  (e.g. `holidays`, `absences`).
- **fora_do_ambito** (optional): what the agent does **not** handle, although a request could mix it in
  (e.g. `what the law says about holidays` for an agent that gives balances). It goes on the A2A card as an
  extension, outside the words the registry searches, and other agents see it as `nao_trata`.
- **skills**: skills to include, by folder name (see [criar-skill.md](criar-skill.md)).
- **tools**: tools from `tools.py`, as `tools.py:function_name`.
- **can_call_agents**: `true` gives the agent the `find_agents` and `call_agent` tools,
  to discover and call other agents over A2A.
- **server.port**: a free port, different from the other agents', to run locally.

## 3. Write the tools (`tools.py`)

A tool is a Python function with type hints and a docstring. ADK shows the docstring to
the model, so explain when and how to use it.

To log a process step in the event log, take `tool_context` and call `log_event`:

```python
from google.adk.tools import ToolContext
from fleet import log_event

def submeter_pedido(colaborador: str, dias: int, tool_context: ToolContext) -> dict:
    """Submits a holiday request."""
    ...
    log_event(tool_context, "pedido_submetido", f"{colaborador}: {dias} days")
    return {"status": "ok"}
```

The process id and the trace id are filled in automatically.

## 4. Run locally

At the repository root, once:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env      # and adjust it
gcloud auth application-default login   # for the model (Agent Platform)
```

Then, in separate terminals:

```bash
set -a; source .env; set +a
uvicorn registry.app:app --port 8000        # A2A registry
python agents/pedidos_ferias/agent.py       # the agent
```

The agent registers itself on start-up and registers again every 30 seconds (heartbeat).
To check:

```bash
curl localhost:8000/agents
curl "localhost:8000/agents/search?q=ferias"
curl localhost:8001/.well-known/agent-card.json
```

To chat with the agent in a web UI, use ADK's:
`adk web --port 8080 agents` (port 8000 belongs to the registry; pick the agent in the list).

## 5. Publish

Open a pull request with the new folder. At this stage publishing to Agent Runtime
(formerly Agent Engine) in the Agentes-POC project is still manual; the automatic step
(merge → deploy → registration) is planned for the "platform" phase. Reference:
[Create an Agent2Agent agent in Agent Runtime](https://docs.cloud.google.com/gemini-enterprise-agent-platform/build/runtime/create-an-a2a-agent).
When the agent runs outside the local machine, set `server.public_url` (or
`AGENT_PUBLIC_URL`) to the URL other agents reach it at.

## How agents find and talk to each other

```
 agent A                         A2A registry                      agent B
    | --- POST /agents (card) -->     |     <-- POST /agents (card) --- |
    |                                 |                                 |
    | find_agents("holidays")         |                                 |
    | --- GET /agents/search -------> |                                 |
    | <-- [agent B, ...] ------------ |                                 |
    |                                                                   |
    | call_agent("agente_b", "...")                                     |
    | --- A2A message/send ------------------------------------------>  |
    |     metadata.process_id = proc-...                                |
    |     header traceparent = 00-<trace id>-...                        |
    | <-- answer -------------------------------------------------------|
```

- The **process id** is born in the first agent that handles the request (or comes in the
  A2A metadata, if the caller already had one) and stays in the session state. It travels
  with every A2A call, so all events of a process have the same id, in every agent.
- The **trace id** travels in the W3C `traceparent` header, so Cloud Trace shows the whole
  chain of calls as a single trace.

## Monitoring

Tax numbers (NIF), social security numbers (NISS) and IBANs are masked before an event is written. Other personal data
in the messages is not, and the traces in Cloud Trace are not masked.

**Event log** (`FLEET_EVENTS_BACKEND`):

- `local` (default): CSV file `process-events.csv`.
- `sheet`: Google Sheet `RH-Agentes/Dados/Registo-Processos`, in the Drive of
  pmai.demo.mail@gmail.com. Columns: timestamp, process_id, trace_id, agente,
  evento, detalhe. As it is a personal Gmail account, access is through that account's OAuth:
  1. In the GCP console (Agentes-POC), enable the Google Sheets API and create a **Desktop**
     OAuth client ID; download `client_secret.json`.
  2. `python -m fleet.google_auth --client-secret client_secret.json` and sign in with the
     pmai.demo.mail@gmail.com account.
  3. Set `FLEET_EVENTS_SHEET_ID` to the Sheet id (it is in the URL).

Automatic events: `pedido_recebido`, `resposta_enviada`, `chamada_agente`,
`resposta_agente`, `erro_chamada_agente`. Tools add their own with `log_event`.

**Tracing** (`FLEET_TRACE_EXPORTER`): `console` prints the spans in the terminal; `gcp`
sends them to Cloud Trace in the credentials' project (the agente-poc service account
already has `cloudtrace.agent`); `otlp` sends them to a local collector such as Jaeger.
The service name is the process (`fleet-portal`, `fleet-executor`), since many agents share it;
the agent is in the step name (`invoke_agent <name>`). `FLEET_SERVICE_NAME` changes it.
