# Processes

A process is a set of agents and skills that follow a defined sequence. In the portal, the
**Processes** menu lets anyone describe one in a chat and see what it needs.

Three things exist today: describing a process and getting a proposal, accepting it (which creates the
new agents and skills as drafts and gathers what is missing), and moving the whole process to
testing. Running the steps one after the other, and going to production, are later phases.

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

## Accept the proposal

Type your name and click **Accept proposal**. The platform writes the instructions and test
questions of each new agent and skill and saves them as **drafts**, with the area, the tools and the
card that the proposal shows. If one can't be written, none is created. A draft doesn't run.

- An agent that already exists is never changed: what it lacks comes in a new skill.
- You can still change the process in the chat. If the steps, agents or skills change, the proposal has
  to be accepted again: only what changed is written again, what is no longer part of the process is
  retired, and nothing of the process runs in testing until everything is ready.
- Deleting the process retires the agents and skills it created.

## Gather the requirements

The page lists each requirement with who is responsible, and the same items show up in the
**Pending** menu. The notices are there; no emails are sent.

| Requirement | How it closes |
|---|---|
| Area with approver, tool, permission, access to a data source | on its own, when the platform sees it is ready (**Check now** looks right away) |
| Deadline of a person, and what happens if they refuse or don't answer | **Define**, on the page |
| Access to an external system, documents, rules | the person responsible clicks **Done** and writes what was decided; the name and time are kept |
| Test cases for the whole process | ask for them in the chat |

An access can be **refused**, with the reason. The process then waits: **Another solution** asks the
assistant for an alternative, such as an agent that already has the access or a step done by a person.
Never write passwords or keys here: the technical team configures them.

## Move to testing

With nothing missing, **Move to testing** puts all the new agents and skills in testing at once. What was
decided in the requirements (documents, templates, rules) is added at the end of the instructions of the agents and skills that need it. The new
agents are born with references to the agents of the steps that follow theirs, even in another area. From
then on these follow the same rules as the ones agents discover: they are forgotten when they stop being valid.
An agent of a process can't be approved on its own, because a process goes to production as a whole.

## How it knows what already exists

By the **A2A card** of each agent (description, capabilities and skills), read from the same registry
agents use to find each other when a request arrives. The name doesn't count. A draft, or an agent the
registry doesn't have, is judged by the card it would publish. All areas are read, not only the
visible ones. The code is in `fleet/cartoes.py`.

"Similar work" on the page uses the card generated from the current definitions, to open quickly,
plus the agent the assistant found closest.

## Where it is kept

One file per process, `processos/<name>.json`, with the proposal, who accepted it, the answers to the
requirements, its history and the last 200 messages of the conversation. The folder is not in Git. The code is in `fleet/processos.py` (rules, requirements and files),
`fleet/arquiteto.py` (assistant), `fleet/redator.py` (writes the definitions) and `fleet/construcao.py` (accept, requirements, move to testing). The assistant only has read-only tools and the one
that saves the proposal. It uses the creator's model (`FLEET_CRIADOR_MODEL`).
