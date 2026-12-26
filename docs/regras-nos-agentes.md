# The rules live in the agents, not in the platform

Since 2026-12-26, everything an agent has to say or decide is written in **its own definition**, where the area approver reads it. The
platform doesn't add instructions to it and doesn't change what it writes.

- `instruction`: what the agent does and how. In a main agent or a reception (templates in `fleet/areas.py`) it also says how to split a
  request, copy each area's answer, say that there is no information to answer a part, and log what no area handles.
- `regras`: the common rules (people, tools, other agents, questions to the person, answer, language). The creator and the templates copy
  them from `fleet/regras.py` when an agent is made. From then on they belong to that agent and are changed like the rest of it.

## What stays in the platform

- Protecting personal data (`fleet/acesso.py`, `fleet/identidade.py`).
- Only calling agents found by their A2A card, and stopping loops and long waits (`fleet/a2a_tools.py`).
- Technical work: telling the agent who asks and which agents helped it before; taking out of an answer the lines meant for another agent
  (`NOT COVERED:`); sending emails; the fixed error notice of the chat; in requests that wait for somebody, confirming who can answer
  and which question, keeping the number and the deadline (`fleet/espera.py`, `fleet/respostas.py`).

Nothing goes back to the platform, or is added to it, without asking the owner of the project first.

## Agents made before

An agent without `regras` works as before: the platform adds the rules to its instructions, delivers the answers itself, reviews them and
translates them. To move one:

```
python scripts/passar_regras.py --ver saldos_ferias    # what would change
python scripts/passar_regras.py saldos_ferias          # a new version, in testing
```

Production doesn't change until that version passes its tests and is approved. The receptions get their new version by themselves, also in
testing. When no agent works the old way, that code can be removed (`fleet/revisao.py`, `entregar_respostas`, the instructions in
`fleet/builder.py`).
