# Areas and main agent

Full architecture document: "Architecture: agents per area" (the project's Claude Doc).
This guide summarises what is already implemented.

## Rules

- **Each area has a main agent.** The areas are those in the approvers Sheet
  (tab `Areas`). The main agent is called `principal_<area>` (e.g.
  `principal_ferias_e_ausencias`); it is the area's entry point and the only agent of the
  area that can be found from outside. It routes and orchestrates; it doesn't solve cases.
- **It is created automatically.** When the creator saves an area's first agent, the
  platform creates the main agent from the template in `fleet/areas.py`, with that agent's
  test questions (the main agent has to route them). Older agents that already have an
  area get their main agent at the portal's next sync.
- **Tested and approved together.** The main agent can't be approved on its own. Approving
  the first specialist approves both, and for that the test questions of both must be
  right. Once the main agent is in production, each new specialist is approved on its own.
- **Visibility.** In the A2A card (and in Agent Registry), the main agent carries the
  `fleet-principal` label and the capabilities of all the area's specialists; each
  specialist carries `fleet-interno`. The `find_agents` and `call_agent` tools only show
  and allow calls to specialists of the same area; from other areas, only main agents.
  Agents with no area stay visible to everyone.
- **Area that doesn't exist = draft.** If the area is not in the approvers Sheet (or has
  no approver), the agent is saved as a **draft**: it doesn't run, not even for testing. The
  missing area shows up in the portal's **Pending** menu for the platform administrators
  (and is logged in the `Pendentes` tab of the approvers Sheet, or in the `pendentes/` folder if the
  Sheet can't be reached; the executor sends those lines to the Sheet later). There is no default approver. When an administrator adds the
  area, the agent goes to testing and gets its main agent at the next sync, or right away with
  **Check now** in Pending.
- **Nothing is tested with something missing.** The same goes for any missing requirement (area,
  tool or permission), however the agent was created. If an agent in production is changed
  and the new version is missing something, the approved version keeps working and the new one waits.

## Language of the replies

Every reply, by email or in the chat, is only in the language of the question. It is a rule of the platform
(`fleet/lingua.py`) for all agents and wins over an agent's own instructions, such as "always answer in two
languages". The first agent says which language the person wrote in, and the platform passes it on with every
A2A call, so it isn't lost when an agent rewords the request.

## Cross-area requests

In an agent that has the common rules in its definition ([rules in the agents](regras-nos-agentes.md)), the agent does all of this by its own
instructions, and writes the final reply. In an older one, the platform delivers and reviews the answers, as described here.

- Whoever receives a request that touches several areas **orchestrates**: splits it, passes
  each part to the main agent of the area that owns the action or the data (not the
  requester's area), waits and combines the answers, saying which area gave each part. The
  process number follows every A2A call, so Monitoring shows the whole path.
- The answers reach the requester **word for word**: the main agent finishes with `entregar_respostas`, and
  the platform puts them together, each under its area when there are several. It only writes the reply
  itself when it has to ask something, an agent failed, or a process was started. Otherwise, if it writes its own
  version anyway, the requester still gets the answers as they came. If one agent
  answered more than once, a review picks the answers that are enough to say everything, and they go whole.
- A main agent that gets a part from **another area's main agent** answers only that part: it can't ask other areas or
  log the rest as having no owner, because the one that passed it on takes care of that.
  The email reception does the same, and in the chat the area's answer goes straight to the employee.
- A request can have **any number of parts**: several areas, several specialists of the same area, several skills of
  one agent. The main agent splits it, sends each agent only its part, gets first the answers that other parts depend
  on, and is sent back when a part has no answer (`partes_sem_resposta`). If no area handles it, a note says so. If an area handles the
  subject but its sources don't give that part, nothing is logged and the note says what the sources don't give.
- A specialist that gets a part that isn't its job says so in a separate `NOT COVERED:` line. The platform takes it
  out of the answer and tells the main agent.
- **Each main agent reviews what its own area's specialists answer** before it uses it (`fleet/revisao.py`). From what the
  A2A cards say each area does, it takes out sentences about other areas'
  subjects, such as "I can't answer that" about something another area answers. It only deletes, never rewrites, and it
  doesn't touch the other areas' answers. The event log keeps the original (`resposta_revista`).
- The chat reception asks **one area at a time**, with the employee's message as they wrote it: that area's main
  agent asks the others. The platform refuses a second area unless the first failed.
- If it isn't sure which area is the owner, it asks the requester; if it can't (e.g. it
  came by email), it uses `enviar_para_triagem`: a `triagem` pending item is left for a person.
- If no area handles the request, it uses `registar_sem_dono`: a `sem_dono` pending item
  in the `Pendentes` tab, which the portal lists in **Pending**, under "Requests no area handles". A person decides
  there whether a new agent or skill makes sense. An agent is never created automatically because of it. Before logging, a model checks that the person really
  asked for it.
- When the chat reception finds no area for a request, no main agent gets it, so the reception logs it itself: a
  `sem_dono` pending item with no area. Its process number leads to the conversation in Monitoring.
- In the test phase these two tools are simulated (they don't write to the pending list).
- **Cross-area test questions.** When other areas already have a main agent in production,
  the creator only saves a new agent with at least one test question that mixes its area
  with another (`entre_areas: true`). The main agent inherits it and has to split and
  combine it.

## Shared resources: one owner per resource

- Each data source (Sheet, Drive folder, email inbox) has **one owning agent**: the
  `dono` in `fontes.yaml`, if it is there; otherwise, the first agent that used it
  (production ones first). A new agent that needs a source with no owner becomes its owner.
- A new agent that needs a source with an owner **doesn't touch it**: the creator refuses
  to save and explains that it should ask the owner, which it finds by searching. If
  only the knowledge is needed, it is taught a skill of the owner.
- An email inbox with an owner already has someone watching it: no other `email_novo`
  trigger is added. The owner of the inbox is its reception agent (next section).
  A reply to an email of a running process goes back to that request (see `processos.md`).
- The creator shows the owners with `ver_donos_de_recursos`.

## The reception of the email inbox

- An inbox with `area_rececao` in `fontes.yaml` has a **reception agent**, for example
  `rececao_caixa_rh`, in the area `Receção de pedidos`. The platform creates it from the template in
  `fleet/areas.py` when it syncs, once some area has its main agent in production. Its test
  questions come from the agents in production, written as emails with a sender: an address
  already in those questions or, failing that, the area's in the approvers Sheet. Until it is approved, it follows the template and those questions. If the area is not in the approvers Sheet, it stays as a draft.
- It answers nothing itself. It picks the area that owns the request from the A2A cards in the
  registry and passes the email, with the sender's name and address, to that area's main agent. If the email mixes
  areas, each one gets its part and the reply puts the answers together. Like a main agent, it gives the
  answers word for word with `entregar_respostas`. The
  platform sends its answer as the reply, always to the address in From: a Reply-To is ignored,
  because the answer can have data of the person that From identifies. An automatic email (an out-of-office reply, a
  delivery failure) is never answered: it stays unread in the inbox for a person. A request that no area handles, or with a doubtful owner, is
  logged for a person (`sem_dono`, `triagem`).
- It is tested and approved in the portal like any agent, on its own. **It becomes the owner
  of the inbox only when it is approved.** Until then the previous owner keeps watching the inbox and
  answers the emails itself. From then on, only the
  reception watches the inbox, even if another agent still has the `email_novo` trigger.
- That other agent should then be changed, in the creator, to drop the trigger and the email tools. If the
  reception is retired and no other agent in production has the trigger, nobody watches the inbox.
  A retired reception is not created again.
- The employee chat has a reception of its own, `rececao_chat`, made and approved the same way (see
  [employee chat](chat-colaboradores.md)). Both also record the answers to the questions that wait for a person
  (see [requests that wait](pedidos-a-espera.md)).
- When the template of an approved reception changes, the new version goes to testing and the approved one keeps working until
  the new one is approved.
- No agent finds the reception (label `fleet-rececao` on its card): it only gives out requests.
- A reply to an email of a running process doesn't go through it: it goes back to that request (see `processos.md`).

## Finding other agents, and the links that are kept

- **Fixed rule: an agent finds another over A2A.** It reads the A2A cards in the registry
  (description, capabilities, skills), never the agent's name or its internal definition. This holds
  for `find_agents`, the main agents (`especialistas_da_area`, `areas_da_organizacao`), the
  chat and email receptions, the creator and the process assistant.
- A main agent's card gathers the capabilities **and skills** of its area's specialists, so that other
  areas find it for what they do. It is published again when a specialist or a skill is added,
  changed or retired. In production it only has what is approved. Specialists stay visible only inside the area.
- `call_agent` refuses an agent that was not found in this request, listed from the registry or kept from
  an earlier one: knowing its name is not enough.
- Agents look for each other at the moment of a request (`find_agents`). No link is set
  when an agent is created; a `depende_de` left in an older `agent.yaml` has no effect.
- When a concrete request finds an agent by searching and that agent answers, the link is
  kept (`caminhos/<stage>/<agent>.json`) and used directly in later requests. Links found
  in tests stay in testing: in production, the first real request finds them.
- A kept link is dropped, and the agent searches again, when the other agent is no longer in
  the registry, is no longer visible from the area, changed what it does, failed, or said
  the subject is not its job (`forget_agent`).
- In Relations, **Links it found by searching** asks the owner (or the area approver)
  whether to keep each one as preferred or always search. Requests don't wait for the
  answer. A preferred link survives a temporary failure and changes to the other agent, but not its removal.
- A request never goes back to an agent it has already been through.
- In Relations, a call to an agent of the same area found by searching shows up under **Links awaiting approval**. The approver of the called
  agent's area approves it there. Calls to a main agent, and from a main agent to the
  specialists of its area, need no approval.

## Tools: MCP server and per-area permissions

- The catalogue tools (Sheets, Drive, Gmail, working days...) are served by the
  **fleet-workspace** MCP server (`fleet mcp`, `mcp` container, port 8300), which registers
  in Agent Registry as an MCP server with its list of tools. Agents use it through ADK's
  `McpToolset` when `FLEET_MCP_URL` is set (it is in docker-compose); without it, the same
  tools run in the agent's process.
- Only the technical team adds tools to the catalogue. If the creator needs one that
  doesn't exist, it saves the agent or skill as a **draft** with the tool in `ferramentas_pedidas`
  and a `ferramenta_em_falta` pending item is left for the technical team. Once the tool is in
  the catalogue, the agent starts using it and goes to testing.
- **Per-area permissions**: the `Ferramentas` tab of the approvers Sheet
  (`area | ferramenta | fonte | confirmado_por`). A tool with no confirmed row for the area
  leaves the agent as a draft (pending item `permissao_em_falta` for the area approver) and
  the MCP server refuses the call. When the approver confirms, the draft clears on its own.
  Without the tab, the prototype doesn't restrict anything; create it with
  `python scripts/preparar_aprovadores.py --ferramentas` (already filled with the tools
  the existing agents use). If the tab exists but can't be read (Google's limit, the network), the last
  permissions read still apply; with none read yet, every tool that needs one is refused.
- Another area's data is obtained by asking the owning agent (that area's main agent), not
  by sharing the tool.
- The server knows who is calling from HTTP headers (agent, area, stage, process); in the
  test phase it simulates writes, as before.

## Where it is in the code

| File | What |
|---|---|
| `fleet/areas.py` | main agent and reception templates, creation, `manter()` (requirements already met and missing main agents) |
| `fleet/ciclo.py` | `rascunho` state, pending issues, joint approval |
| `fleet/agent_card.py` | `fleet-principal`, `fleet-interno` and `fleet-rececao` labels |
| `fleet/gatilhos.py` | which agent watches the inbox, and where each email goes |
| `fleet/a2a_tools.py` | `visivel()`: filter for `find_agents` and `call_agent` |
| `fleet/builder.py` | main agent tools: `especialistas_da_area`, `areas_da_organizacao` (from the cards, `fleet/cartoes.py`), `registar_sem_dono`, `enviar_para_triagem` |
| `fleet/recursos.py` | owner of each source and the check at creation |
| `fleet/caminhos.py` | links found by searching: when they are kept, used and dropped |
| `fleet/relacoes_mapa.py` | links awaiting approval and approved links |
| `fleet/mcp_workspace.py` | fleet-workspace MCP server and registration in Agent Registry |
| `fleet/permissoes.py` | `Ferramentas` tab: per-area permissions |
| `fleet/pendentes.py` | `Pendentes` tab of the approvers Sheet (`area_em_falta`, `sem_dono`, `triagem`) |

## Prototype limits

Visibility is enforced by our tools, not by IAM permissions: anyone who knows a
specialist's address can call it directly (for example with `fleet chamar`, which is an
admin tool). Likewise, the MCP server trusts the headers the agents send: it only serves
the platform's internal network.
