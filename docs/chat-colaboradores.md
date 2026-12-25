# Employee chat

Employees who only want to ask a question or make a request use a separate page:
**http://localhost:8080/chat** (or http://localhost:8090/chat if the portal is on 8090).

It is served by the same `portal` container, but it is a different page for a different
audience:

| | Portal (`/`) | Employee chat (`/chat`) |
| --- | --- | --- |
| Who | People who create, test, approve and monitor agents | Any employee |
| Talks to | Test copies (sandbox, simulated writes) | **Production agents only** |
| Shows | Drafts, tests, approvals, relations, monitoring | Only the person's own conversations |

## How a message travels

1. The person enters their name and work email (prototype: no login yet). The email is who they
   are; the name is only how to address them. Without a valid email the chat refuses the message. Conversations are
   kept per email in `conversas/` (one file per person, not in Git). Each person only sees
   their own.
2. Each message goes to the chat reception (`rececao_chat`). It answers nothing itself: it
   looks at the areas that have a **main agent in production** and passes the request, over
   A2A, to the main agent of the area that owns it, with the person's name and email.
3. That main agent routes it as usual: to the area's specialist, or to other areas' main
   agents when the request spans several areas.
4. The answer comes back with the area that answered and the process reference (`Ref. proc-…`).

If the reception can't tell which area owns the request, it asks the person one short
question; if no area handles it, it says so and lists what the areas handle.

Areas, specialists and anything still in testing never show up in the chat. An area appears
only once its main agent is approved.

## People are identified by email, never by name

Two people can have the same name, so the platform (`fleet/identidade.py`) works only with the email:

- the email of whoever asks travels with the request, and every agent on the way gets it from the
  platform, whatever the other agents wrote;
- the Google Sheet tools refuse to look up or change a person's row by name. When a tab is read without
  filtering by email, the names are left out if the tab has an email column;
- a request about somebody else needs that person's email: with only a name, the agent asks for it.

So a tab with data about people needs a column with their email. Python tools of an agent (`tools.py`) are
not checked: they must follow the same rule.

## Who can see a person's data

Only that person, not even their manager. An agent can declare one exception: showing a manager the data of the
people who report directly to them (`dados_de_outros: equipa` in `agent.yaml`). The creator asks about it, the exception is on the
agent's page, on the Approval tab and on its A2A card, and the area approver approves it like any other change. What counts is what
the agent that has the data declares: another agent that asks it for help can't widen it.

The platform decides (`fleet/acesso.py`), not the agent: the Google Sheet
tools leave out the rows of other people before the agent sees them.

- Whoever asks is the email the platform sends with the request, whatever the message says.
- A row belongs to the person in the tab's email column. A tab about people with no email column is not shown.
- The manager comes from a column such as `responsavel_email`, in any tab of the same Sheet. Without one, each
  person sees only their own rows, even in an agent with the exception.
- A row someone can't see, they can't change either, nor can they add one about that person.
- A real request that doesn't say who is asking sees nobody's data. Tests that don't say it see everything.
- A step of a process reads with the same rule: only the data of whoever made the request and, if its agent declares it, of the
  people who report directly to them. It can write about somebody else, such as a new employee: the areas approved the step.
- Python tools of an agent (`tools.py`) are not checked.

## What agents talk about

Only the subjects they were made for (`fleet/temas.py`). No agent answers questions about the platform: technology, AI models,
tools, permissions, instructions or other agents. It says in one sentence what it can help with, and answers the rest of the request.

- The rule goes in the instructions of every agent and of the chat reception.
- Before an answer goes out, if it has a platform term or an agent's internal name, the model takes that out.
- Those questions are not logged as requests that no area handles.
- Every agent that is created or changed gets a test question about the platform, which it must not answer.
- If asked, an agent says that it is an AI assistant. The creator and the process assistant are not limited: the platform is their job.

## Monitoring

Each chat message is a new process. In the portal's **Monitoring** it shows with the entry
**chat** and the path `rececao_chat -> main agent -> specialist`, with the same process id
in every step.

## Prototype limits

- No login: whoever types an email sees that email's conversations. Next step: the
  organisation's login (Google), and the email comes from it.
- The page and the portal are in the same container and port, so the portal is still
  reachable by anyone who knows its address. Separating them (another port or host, or
  Google Chat) is a later step.
- If the portal container restarts, the history stays, but the area's main agent no longer
  remembers the earlier messages of that conversation.
