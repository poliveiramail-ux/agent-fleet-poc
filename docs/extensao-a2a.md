# The platform's A2A extension

`urn:agent-fleet:request-context:v1`

What the platform adds to an A2A request so that a chain of agents works as one. Each agent's card declares it in
`capabilities.extensions`, as not required: any A2A client can call an agent without it.

- The data goes in the request's `metadata`, under the URI above. The message lists the URI in `extensions`, and the
  request sends it in the `A2A-Extensions` header.
- It is only sent to agents that declare it. An agent from elsewhere gets the message alone, without who is asking.
- An agent believes this data, so it only accepts requests with the platform's key
  ([who can call the agents](correr-em-contentores.md#who-can-call-the-agents)).

| Field | What it says |
| --- | --- |
| `process_id` | The request this call belongs to, the same in every agent |
| `caller` | The agent that is calling |
| `cadeia` | The agents the request already went through, separated by commas: none is called again |
| `pessoa` | Who made the request, `Name <email>` |
| `canal` | Where the request came from (chat, email) |
| `lingua` | The language the person wrote in, in English |
| `parte` | `1`: this is one part of a request; the caller handles the rest |
| `passo` | The step of a process the platform gave this agent |
| `consulta` | `1`: another agent of a process asks for help; no data may be changed |
| `simular` | `1`: the request comes from a test; no data is changed |

A change that breaks agents already using it needs a new URI (`:v2`).

## Card version

`version` is the agent's own version followed by a code that changes with the agent: its card, instructions, tools,
skills or model (for example `0.1.0+3f9a1c2e`). Two cards with the same version describe the same agent.
