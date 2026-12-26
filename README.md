# Agent Fleet — PoC

Proof of concept of a platform where many people in the organisation can create **skills** and **agents** in a decentralised way, and those agents can **coordinate with each other**.

> Status: agent and skill templates, shared library and A2A registry ready and tested locally. The HR agents have not been created yet.

## Planned architecture

| Layer | Technology |
|---|---|
| Agent framework | Google **ADK** (Agent Development Kit) |
| Runtime | **Agent Runtime** (formerly Vertex AI Agent Engine) of **Gemini Enterprise Agent Platform**, GCP project `Agentes-POC`, service account `agente-poc` |
| Models | Gemini or Claude, through the Agent Platform Model Garden |
| Agent-to-agent communication | **A2A** protocol, with a central registry of *Agent Cards* |
| Tools | **MCP** + Google tools for Workspace access (Gmail, Drive, Sheets) |
| Knowledge base | Google Drive folder indexed with **Agent Search** (formerly Vertex AI Search) |
| HR email inbox | Personal (consumer) Gmail account, accessed via OAuth (consent screen) |
| Monitoring | Process event log in a **Google Sheet** (at this stage) + **Cloud Trace** |

> Note: in April 2026 Google renamed Vertex AI to **Gemini Enterprise Agent Platform** ("Agent Platform"). The API keeps the `aiplatform.googleapis.com` endpoint.

### Skills vs agents

- **Skill**: a reusable capability (instructions, tools, prompts) that an agent includes. It has no address of its own; it runs inside the agent that uses it.
- **Agent**: an autonomous service, published to Agent Runtime, with its own *Agent Card* in the A2A registry. Other agents discover it and call it over A2A.

Users create both **by chatting with the creator agent** in the portal, with no code: they pick tools from a ready-made catalogue and data sources. Everything goes through a **test phase** (isolated copy, simulated actions, test questions marked as right) and only reaches production once the set approver approves it. See [create without code](docs/criar-sem-codigo.md).

Users can also describe a **whole process**, and the portal proposes the areas, agents and skills it needs, with a diagram. For now it only proposes. See [processes](docs/processos.md).

Employees who only want to ask something use a separate page, the **employee chat** at `/chat`: it only talks to production agents, through each area's main agent. See [employee chat](docs/chat-colaboradores.md).

Each area of the organisation has a **main agent**, the area's entry point, created automatically with the area's first agent; the area's other agents are only visible inside it. See [areas and main agent](docs/areas-e-agente-principal.md).

## Test scenario: HR service

An email inbox (personal Gmail account, accessed via OAuth) acts as the HR inbox and receives requests. Each process step is logged in a Google Sheet of events, and the technical traces in Cloud Trace.

1. **Reception agent**: reads the emails, understands the request and routes it, over A2A, to the right agent (discovered in the registry).
2. **Legal agent**: answers questions about the Portuguese Labour Code (law only, no internal policies at this stage).
3. **Holiday agent**: looks up holiday data in a Google Sheet, can submit requests, and asks the legal agent over A2A when there are legal questions.

Later, a Drive folder will act as the knowledge base with the description of the internal processes.

### Decentralisation test

A user adds, from the templates, a **new skill** and a **new agent**. The reception agent starts using them **without any change to its code**, just because the new agent shows up in the A2A registry.

## Repository layout

```
fleet/      Shared library: Agent Card, self-registration, tracing, process id, event log, skills,
            tool catalogue, lifecycle, creator agent, portal and platform
registry/   Central registry of Agent Cards (A2A), with producao and teste stages
templates/  Templates to create agents and skills by hand (technical path)
agents/     One folder per agent (agent.yaml, ciclo.json)
skills/     Shared skills (SKILL.md)
publicado/  Approved versions, the ones that run in production
fontes.yaml Data sources agents can use (ids in .env)
docs/       criar-sem-codigo.md, processos.md, pedidos-a-espera.md, areas-e-agente-principal.md, correr-em-contentores.md, criar-agente.md, criar-skill.md, testar-com-credenciais.md
tests/      Tests with fake models, no GCP
```

Code identifiers, file names, stored states (`teste`, `producao`...), commands (`fleet arrancar`) and Sheet headers stay in Portuguese so existing data keeps working; everything users see is in English.

## Getting started

```powershell
python -m venv .venv
.venv\Scripts\activate            # on Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"
pytest                             # no GCP or real model needed

fleet arrancar                     # portal and all agents in a single window
```

Or in containers, as in the final version (portal + shared agent executor,
catalogue in Google Agent Registry): `docker compose up --build`. See
[run in containers](docs/correr-em-contentores.md).

Then open the portal at http://localhost:8080 and click **+ Create**; the assistant decides whether it is a new agent or a skill for an agent that already exists.
Each agent or skill created stays **in testing** (production agents can't find it
and writes and emails are simulated) until it is tested and approved in the portal.

Guides: [create without code](docs/criar-sem-codigo.md) · technical path:
[create an agent](docs/criar-agente.md) · [create a skill](docs/criar-skill.md).

## Phased plan

1. PoC with one process (HR service).
2. Second agent + A2A communication.
3. Platform: templates, registry and automatic publishing.
