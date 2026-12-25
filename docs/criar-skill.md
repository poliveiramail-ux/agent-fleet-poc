# How to create a skill

A skill is a reusable capability (instructions + tools) that any agent can include. It
has no address of its own: it runs inside the agent that uses it. It follows the open
Agent Skills standard (`SKILL.md`), which Google ADK supports out of the box.

```
skills/<name>/
  SKILL.md     description + instructions
  tools.py     Python tools (optional)
  references/  supporting documents the model can read (optional)
```

## 1. Create the folder from the template

```bash
python -m fleet.new skill converter-moeda
```

Creates `skills/converter-moeda/`. The name is lowercase with hyphens and must match the
folder name.

## 2. Edit `SKILL.md`

The top of the file (between `---`) is the skill's card:

```yaml
---
name: converter-moeda
description: Converts amounts between euros and other currencies. Use when the request involves exchange rates.
metadata:
  adk_additional_tools:      # functions in tools.py the skill makes available
    - converter_moeda
  tags: [exchange rate, currency]   # go into the Agent Card of whoever includes it
  examples:
    - How much is 100 dollars in euros?
---
```

- **description** is what the model reads to decide whether to load the skill: say what
  it does and when to use it.
- **tags** and **examples** go into the Agent Card of the agents that include the skill,
  and the A2A registry uses them in searches. A new skill therefore makes the agent
  findable by those capabilities.

Below the card come the instructions, in Markdown: the steps the model should follow when
it uses the skill.

## 3. Write the tools (`tools.py`)

Python functions with type hints and a docstring, one for each name in
`adk_additional_tools`. Names must be unique within an agent (prefer `converter_moeda`
to `converter`). To log a process step, use `log_event(tool_context, "event", "detail")`,
as in agents.

## 4. Include the skill in an agent

In the agent's `agent.yaml`:

```yaml
skills:
  - converter-moeda
```

The agent looks for the skill first in `agents/<agent>/skills/` and then in `skills/` at
the repository root (and in `FLEET_SKILLS_PATH`, if set). A skill used by only one agent
can live inside its folder; a shared skill goes in `skills/`.

## How the agent uses the skill

ADK only shows the model each skill's name and description. When a request needs it, the
model calls `load_skill` and gets the instructions from `SKILL.md`. That way an agent can
include many skills without filling up the model's context with their instructions.

The skill's tools are there from the start of the request, next to the agent's own. ADK
would only add them after `load_skill`, but Claude refuses a request whose list of tools
changes halfway. Catalogue tools (`fleet_ferramentas`) go through the MCP server and its
area permissions, like the agent's.

## Testing

`pytest` at the root runs the platform tests; `tests/test_skills.py` shows how to test a
skill with a fake model, without spending calls on the real model.
