# Create agents and skills without code

Anyone can create an agent or teach a new ability (skill) to an agent that already
exists, **just by chatting** with the creation assistant in the portal. Nothing goes
to production without being **tested and approved**.

## Start the platform (once, whoever runs the PC or server)

On Windows (PowerShell), in the repository folder:

```powershell
.venv\Scripts\activate
pip install -e ".[dev]"
fleet arrancar
```

`.env` is read automatically (no `source` needed). A single window runs everything:

| What | Where |
|---|---|
| Portal | http://localhost:8080 |
| A2A registry | http://localhost:8000 |
| Each agent | ports from 8101, picked automatically |

The ids of the holiday Sheet and the knowledge base folder come from `.env`
(`FERIAS_SHEET_ID`, `KB_FOLDER_ID`). The data sources agents can use are in
[`fontes.yaml`](../fontes.yaml).

The portal's left-hand menu has **Agents** (agents and skills), **Processes**
(design a [whole process](processos.md)), **Tests** (what is waiting to be tested),
**Pending** (what is missing before something can be tested, and who has to handle it), **Monitoring** and **Administration** (approvers Sheet).

## 1. Create: chat with the assistant

In the portal, click **+ Create** and describe what you need, in your own words, for example:

- "Handle the absence justifications that arrive by email."
- "Work out the working days in a holiday request."

You don't need to know whether it is an agent or a skill: **the assistant decides** and says why.
It looks for agents that already handle the same subject. If one exists, it teaches it
the new ability (a skill); if none exists, or it is a different responsibility (another
process, owner, approver or data), it creates a new agent.

The assistant asks about the goal, what data it uses, what actions it takes, whether it
asks other agents for help, whether it handles emails on its own and **which area** it
belongs to, and suggests test questions. It doesn't ask who approves: it uses that area's
approver from the **approvers list**.

Before saving something new **or a change**, it **checks for overlaps and contradictions**
(`fleet/sobreposicao.py`):

- **Overlap:** a model compares the new A2A card with the card of **every** existing agent and skill, in any area, one
  by one and by meaning. It doesn't see their names. It finds the same work, part of it, or cards so general that it isn't clear
  who answers a question.
- **Contradiction:** with those that deal with the same subject, it compares the rules (deadlines, amounts, who approves).
  This is the only point where it reads instructions, because cards have no rules.

It explains what it found and suggests a solution: teach the existing one, or make one of the cards more precise. Nothing is
saved while a point is open, or if the check can't be done. You can decide to keep things as they are and say why: the platform
only accepts that decision if you wrote it in the chat after the assistant explained the point (`fleet/decisoes.py`). If you keep a new agent because the old one is going to end, and the new one still gets its data from the old one, the
assistant warns you and suggests what to do. The result
and your decisions are kept in the history.

The card says **what the agent does and on which data**, with two or three example questions, and never what it doesn't
do: that changes as other agents are created. It shows a summary and only saves after you confirm.

### Approvers list per area

It is the Google Sheet `RH-Agentes/Dados/Aprovadores` (tab `Areas`: area, descricao,
aprovador, email, suplente, ativo), created once with:

```powershell
python scripts/preparar_aprovadores.py
```

and with its id in `APROVADORES_SHEET_ID` in `.env`. To change who approves an area, just
edit the Sheet: approval in the portal always reads the current approver and deputy.

To use another Sheet, open **Administration** (gear icon, at the bottom of the left-hand
menu), paste its link, type your name and save. The Sheet is only accepted if the platform
can open it and it has at least one active area with an approver. The choice is kept in
`definicoes.json`, applies to every container with no restart, and takes precedence over
`.env`; the page also shows who changed it and when.

No code is written: actions come from a **catalogue of ready-made tools**.

| Tool | What it does | Changes data? |
|---|---|---|
| `sheet_ler` | reads a tab of a Google Sheet, with a filter | no |
| `sheet_acrescentar` | adds a row (e.g. log a request) | yes |
| `sheet_atualizar` | changes a row (e.g. approve a request, change a balance) | yes |
| `kb_procurar` | searches and reads documents in the knowledge base (Drive) | no |
| `email_ler` | reads emails from the HR inbox | no |
| `email_responder` | replies to an email and marks it as read | yes |
| `email_enviar` | sends a new email | yes |
| `perguntar_esperar` | asks somebody for an authorisation, information or a task, and ends until the answer comes: see [requests that wait](pedidos-a-espera.md) | yes |
| `data_hoje` | today's date and day of the week | no |
| `dias_uteis` | working days between two dates, excluding weekends and public holidays | no |
| `agentes_chamar` | looks up other agents and asks them for help (A2A) | no |

People's rows are looked up by **email, never by name**: see
[employee chat](chat-colaboradores.md#people-are-identified-by-email-never-by-name).

Trigger: `email_novo` makes a production agent watch the HR inbox (every minute; each email is tagged
with the `agentes-recebido` label). Only one agent watches it: the inbox's reception, which the platform
creates and which passes each email to the right area. See
[the reception of the email inbox](areas-e-agente-principal.md#the-reception-of-the-email-inbox).

## 2. Test

Once created, the agent or skill is **In testing**:

- it only runs as a **test copy**: production agents can't find it;
- everything that **changes data is simulated**: writing to the Sheet or sending an email
  shows what would have been done, in orange, but does nothing. Reads use the real data;
- a skill is tested with the test copy of the agent it was taught to; that agent's
  production copy stays without it.

In the portal's **Test** tab:

1. chat with it the way an employee would;
2. click **Run all** to run the test questions;
3. mark each answer as **Right** or **Wrong** (with a note of what failed).

A question about the data of whoever asks needs their work email in its `email` field. It goes with the question as
in a real request; without it, the agent can only ask for the email.

If something is wrong, ask the assistant to fix it. Each change creates a new version
and clears the test results, which have to be run again.

### What it relates to

The **Relations** tab shows a **workflow** (n8n style) read from left to right: where
the request comes in (portal, the HR inbox if it has the email trigger, other agents that
call it), the agent, and where the answer goes out (answer to the requester, emails,
writes to Sheets, the latter marked as simulated in testing). Below the agent is what it
uses along the way: its skills, the data it looks up and the other agents it asks for
help. For a skill, it shows the workflow of each agent that learns it, with the skill
highlighted. The links are:

- **declared**: skills it uses, agents that learn the skill, data sources, and other
  agents or skills that use the same sources;
- **likely**: agents it should ask for help (their capabilities appear in the
  instructions) and agents that should call it once it is in production;
- **seen in tests**: real calls between agents during the tests;
- **awaiting approval**: calls seen in tests that were not declared; the approver of
  the called agent's area decides whether they stay.

## 3. Approve

In the **Approval** tab, the person set as approver types their name and clicks
**Approve and move to production**. This is only possible if:

- all test questions are marked as right **in this version**;
- the name is that of the area's approver (or deputy), in the current approvers list;
- for an agent, all skills in its `agent.yaml` are already in production.

On approval, the definition is copied to `publicado/`, the agent registers in the registry
as production (other agents can now find it) and its actions are no longer simulated. The
approval is kept in the history (`ciclo.json`: who, when, which version).

Changing an agent in production doesn't take it out of production: the approved version
keeps working and the new one runs alongside, in testing, until it is approved.
**Retire from production** stops it.

## Monitoring: what happened to each request

In the portal, the **Monitoring** menu option shows what is in the event log (the local CSV
or the Registo-Processos Sheet, depending on `FLEET_EVENTS_BACKEND`):

- **Requests received per agent**: a bar chart and a table with the requests received,
  how many came from other agents, the calls to other agents, the tools used, the
  simulated actions and the errors. It can be filtered by Production or Test.
- **Requests**: the list of requests, with the entry (portal, test, email inbox or another
  agent), the agents involved and the status. Clicking a request shows the
  **request path**: a diagram with one column for the entry, one for each agent and one
  for the exit, with the request, the calls between agents and the answers, each tool used
  (in orange if it was simulated, in red if it failed) and the final answer. Below are all
  the events, and at the top the trace id, to find the same request in Cloud Trace.

Each request that comes in through the portal or by email is a new process (a process id).
When an agent calls another, the process id follows the request, so the path brings all
the agents together.

## Where everything lives

```
fontes.yaml                     data sources (names -> ids in .env)
agents/<name>/agent.yaml        current definition (generated by the assistant)
agents/<name>/ciclo.json        state, tests, approvals, history
skills/<name>/SKILL.md          skill (instructions + catalogue tools)
definicoes.json                 settings changed in Administration
publicado/agents|skills/<name>  approved version, the one that runs in production
```

There is no login in the portal yet: the approver's name is whatever is typed, and
Administration is open to anyone who can open the portal. For the
production platform, the portal will use each person's Google account.

## Limitations at this stage

- If the catalogue doesn't have the tool you need, the assistant says what is missing;
  that tool has to be added to `fleet/catalogo.py` by the technical team.
- The knowledge base is searched by words (no Agent Search yet). Documents are split at their headings, so
  use one heading per article or subject.
- Everything runs on one PC (`fleet arrancar`); deploying to Agent Runtime comes later.
- The technical path (agent.yaml + tools.py by hand) still exists:
  [criar-agente.md](criar-agente.md).
