# Agent Fleet: rules for changing this repository

## An agent finds another over A2A. Always.

Whenever an agent, or a part of the platform acting for one, has to find who can do something, it uses the
A2A protocol: the **A2A cards in the registry** (description, capabilities and skills).

- Never search or choose by the agent's **name**, and never by reading `agent.yaml` or other internal files.
- Use `fleet/registry_client.py` (`search`, `listar`) or `fleet/cartoes.py`, which reads from it.
  In conversations, `find_agents`.
- An agent may be called without a new search only if it keeps a reference from an earlier request
  (`fleet/caminhos.py`) or found it earlier in the same conversation.
- Only at design time (creator and process assistant), an agent that isn't registered, such as a draft, is
  judged by the card it would publish (`cartoes.gerados`). If the registry can't be reached during a request, say so: don't fall
  back to the files.
- What isn't on the card can't be found: a new agent needs a good description and capabilities.

`tests/test_regra_a2a.py` protects this rule. When you add a place where agents look for each other, add it there.

## Conventions

- Screens, documentation and prompts in English; internal names, files and states in Portuguese. Agents
  reply in the user's language.
- Tests: `pip install -e ".[dev]"` and `pytest`.
