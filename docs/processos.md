# Processes

A process is a set of agents and skills that follow a defined sequence. In the portal, the
**Processes** menu lets anyone describe one in a chat and see what it needs.

**What exists today is the proposal.** Nothing is created from it: no agents, skills, areas,
accesses or requests. Creating the agents, gathering the requirements, testing and running a
process are later phases.

## Describe a process

1. In **Processes**, click **+ Describe a process** and say what starts it, what happens step by
   step, who decides and which systems are used, in your own language.
2. The assistant looks at the existing agents, skills, areas, data sources and tools, asks what is
   missing and saves a first proposal. The page of the process opens by itself.
3. Correct it in the chat on that page. Each change replaces the saved proposal. You can close the
   portal and go on another day: the conversation is kept with the process.

## Types of step

| Type | Who does it | Example |
|---|---|---|
| Agent | an agent, possibly with a skill | prepare the contract |
| External system | an agent, with a tool connected to the system | register in the payroll software |
| Person | someone validates, authorises or does a task by hand | authorise the admission |

A person step says who decides, by when, and what happens on a refusal.

## What the page shows

- **Diagram**: one lane per area, the steps in order, and the way back after a refusal.
- **Steps**: who does each one and whether the agent exists, is new, or exists and has to change
  (it needs a tool it doesn't have).
- **What it would create**: agents, skills, area main agents and areas. "Born knowing" are the
  agents of the process that a new agent will already have a reference to when it is created.
  "Card" is what the new agent will present on its A2A card. "Why new" says why no existing agent
  can do the work, and "Similar work" shows the closest ones.
- **What is needed before testing**: areas and approvers, tools, accesses, permissions and
  definitions that are missing, with who is responsible.

New, existing and missing are worked out each time the page opens, from what the platform has at
that moment.

## How it knows what already exists

By the **A2A card** of each agent (description, capabilities and skills), read from the same registry
agents use to find each other when a request arrives. The name doesn't count. A draft, or an agent the
registry doesn't have, is judged by the card it would publish. All areas are read, not only the
visible ones. The code is in `fleet/cartoes.py`.

"Similar work" on the page uses the card generated from the current definitions, to open quickly,
plus the agent the assistant found closest.

## Where it is kept

One file per process, `processos/<name>.json`, with the proposal, its history and the last 200
messages of the conversation. The folder is not in Git. The code is in `fleet/processos.py` (rules and files) and
`fleet/arquiteto.py` (assistant). The assistant only has read-only tools and the one
that saves the proposal. It uses the creator's model (`FLEET_CRIADOR_MODEL`).
