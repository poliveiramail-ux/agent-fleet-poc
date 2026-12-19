# Como criar um agente

Um agente é um serviço autónomo: tem um nome, um Agent Card A2A, regista-se no
registo central e pode ser chamado por outros agentes. Cada agente é uma pasta em
`agents/` com três ficheiros:

| Ficheiro | Para quê |
|---|---|
| `agent.yaml` | nome, descrição, modelo, instruções, capacidades, skills, ferramentas, porta |
| `tools.py` | ferramentas próprias do agente (funções Python) |
| `agent.py` | ponto de entrada; normalmente não se mexe |

Tudo o resto (Agent Card, auto-registo, tracing, process id, registo de eventos)
vem da biblioteca comum `fleet/`, igual para todos os agentes.

## 1. Criar a pasta a partir do template

```bash
python -m fleet.new agent pedidos_ferias
```

Cria `agents/pedidos_ferias/`, já com o nome substituído. Os nomes de agentes usam
`_` (não hífens), porque o ADK exige identificadores Python.

## 2. Editar `agent.yaml`

- **description**: o que o agente faz. Os outros agentes leem isto para decidir se o
  chamam; seja concreto.
- **model**:
  - `gemini-3.5-flash` (Gemini), pela Gemini Enterprise Agent Platform (ex-Vertex AI);
  - `claude-sonnet-5-5`, Claude pelo Model Garden da mesma plataforma (precisa de
    quota no projeto Agentes-POC);
  - `anthropic/claude-sonnet-5-5`, Claude pela API da Anthropic, com a chave em
    `ANTHROPIC_API_KEY` no `.env`. É faturado na conta Anthropic e não no GCP.
- **instruction**: as instruções de sistema.
- **capabilities**: palavras-chave pelas quais o agente é encontrado no registo
  (ex.: `férias`, `ausências`).
- **skills**: skills a incluir, pelo nome da pasta (ver [criar-skill.md](criar-skill.md)).
- **tools**: ferramentas de `tools.py`, como `tools.py:nome_da_funcao`.
- **can_call_agents**: `true` dá ao agente as ferramentas `find_agents` e `call_agent`,
  para descobrir e chamar outros agentes por A2A.
- **server.port**: uma porta livre, diferente da dos outros agentes, para correr localmente.

## 3. Escrever as ferramentas (`tools.py`)

Uma ferramenta é uma função Python com type hints e docstring. O ADK mostra a
docstring ao modelo, por isso explique quando e como a usar.

Para registar um passo do processo na folha de registo, receba `tool_context` e
chame `log_event`:

```python
from google.adk.tools import ToolContext
from fleet import log_event

def submeter_pedido(colaborador: str, dias: int, tool_context: ToolContext) -> dict:
    """Submete um pedido de férias."""
    ...
    log_event(tool_context, "pedido_submetido", f"{colaborador}: {dias} dias")
    return {"status": "ok"}
```

O process id e o trace id são preenchidos automaticamente.

## 4. Correr localmente

Na raiz do repositório, uma vez:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env      # e ajuste
gcloud auth application-default login   # para o modelo (Agent Platform)
```

Depois, em terminais separados:

```bash
set -a; source .env; set +a
uvicorn registry.app:app --port 8000        # registo A2A
python agents/pedidos_ferias/agent.py       # o agente
```

O agente regista-se sozinho no arranque e volta a registar-se a cada 30 segundos
(heartbeat). Para confirmar:

```bash
curl localhost:8000/agents
curl "localhost:8000/agents/search?q=ferias"
curl localhost:8001/.well-known/agent-card.json
```

Para conversar com o agente numa interface web, use a do ADK:
`adk web --port 8080 agents` (o porto 8000 é do registo; escolha o agente na lista).

## 5. Publicar

Abra um pull request com a pasta nova. Nesta fase a publicação no Agent Runtime
(ex-Agent Engine) do projeto Agentes-POC ainda é manual; o passo automático
(merge → deploy → registo) está previsto para a fase "plataforma". Referência:
[Create an Agent2Agent agent no Agent Runtime](https://docs.cloud.google.com/gemini-enterprise-agent-platform/build/runtime/create-an-a2a-agent).
Quando o agente corre fora da máquina local, defina `server.public_url` (ou
`AGENT_PUBLIC_URL`) com o URL pelo qual os outros agentes lhe chegam.

## Como os agentes se encontram e falam

```
 agente A                        registo A2A                      agente B
    | --- POST /agents (card) -->     |     <-- POST /agents (card) --- |
    |                                 |                                 |
    | find_agents("férias")           |                                 |
    | --- GET /agents/search -------> |                                 |
    | <-- [agente B, ...] ----------- |                                 |
    |                                                                   |
    | call_agent("agente_b", "...")                                     |
    | --- A2A message/send ------------------------------------------>  |
    |     metadata.process_id = proc-...                                |
    |     header traceparent = 00-<trace id>-...                        |
    | <-- resposta -----------------------------------------------------|
```

- O **process id** nasce no primeiro agente que trata o pedido (ou vem nos metadados
  A2A, se quem chamou já o tinha) e fica no estado da sessão. Viaja em cada chamada
  A2A, por isso todos os eventos de um processo têm o mesmo id, em todos os agentes.
- O **trace id** viaja no cabeçalho W3C `traceparent`, por isso o Cloud Trace mostra
  a cadeia de chamadas completa como um só trace.

## Monitorização

**Registo de eventos** (`FLEET_EVENTS_BACKEND`):

- `local` (omissão): ficheiro CSV `process-events.csv`.
- `sheet`: Google Sheet `RH-Agentes/Dados/Registo-Processos`, no Drive de
  pmai.demo.mail@gmail.com. Colunas: timestamp, process_id, trace_id, agente,
  evento, detalhe. Como é uma conta Gmail pessoal, o acesso é por OAuth dessa conta:
  1. Na consola GCP (Agentes-POC), ative a Google Sheets API e crie um OAuth client
     ID do tipo **Desktop**; descarregue o `client_secret.json`.
  2. `python -m fleet.google_auth --client-secret client_secret.json` e entre com a
     conta pmai.demo.mail@gmail.com.
  3. Defina `FLEET_EVENTS_SHEET_ID` com o id da Sheet (está no URL).

Eventos automáticos: `pedido_recebido`, `resposta_enviada`, `chamada_agente`,
`resposta_agente`, `erro_chamada_agente`. As ferramentas acrescentam os seus com
`log_event`.

**Tracing** (`FLEET_TRACE_EXPORTER`): `console` imprime os spans no terminal; `gcp`
envia para o Cloud Trace do projeto das credenciais (a service account agente-poc
já tem `cloudtrace.agent`); `otlp` envia para um coletor local como o Jaeger.
