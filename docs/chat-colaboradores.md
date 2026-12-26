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
2. Each message goes to the chat reception (`rececao_chat`), an agent like the others: it shows in the portal,
   has test questions and is approved. The portal finds it by its A2A card in the registry (label `fleet-chat`). Until
   it is approved, an internal piece with the same instructions does the job. It answers nothing itself: it
   looks at the areas that have a **main agent in production** and passes the request, over
   A2A, to the main agent of the area that owns it, with the person's name and email.
3. That main agent routes it as usual: to the area's specialist, or to other areas' main
   agents when the request spans several areas.
4. The answer comes back with the area that answered and the process reference (`Ref. proc-…`).

If the reception can't tell which area owns the request, it asks the person one short
question; if no area handles it, it logs it for a person to look at later and says only that
there is no information to answer it. If no agent answers, the page
shows an error notice, never an answer written by the platform.

If agents asked this person something (see [requests that wait](pedidos-a-espera.md)), a new conversation shows those questions.
Choosing one writes its reference in the message; the reception records the answer.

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

## Rules every agent has in its instructions

The rules below are part of each agent's own instructions, where the area approver reads them. The creator
always writes them, from the text in `fleet/regras.py`, and so do the templates of the main agents and the receptions (`fleet/areas.py`):

1. **Adding or changing data:** only the data of the person who makes the request, unless the agent declares
   whose data it can also change, at whose request, and how it checks that. The creator asks about this.
2. **Looking up data:** only the data of the person who makes the request, unless the agent declares that it also shows
   the data of the people who report directly to them. The creator asks about this too, and shows both answers in the summary.
3. **Subjects:** the agent speaks only about what it was made for, and doesn't answer questions about the platform.

The platform doesn't check that an agent follows them: they are as good as the model that reads them. To measure it after
changing the text or the model: `scripts/ensaiar_regras.py`.

## What the Sheet tools refuse, whatever the agent's instructions say

A person's rows are only for that person and their manager. The platform decides (`fleet/acesso.py`), not the agent: the Google Sheet
tools leave out the rows of other people before the agent sees them.

- Whoever asks is the email the platform sends with the request, whatever the message says.
- A row belongs to the person in the tab's email column. A tab about people with no email column is not shown.
- The manager comes from a column such as `responsavel_email`, in any tab of the same Sheet. Without one, each
  person sees only their own rows.
- A row someone can't see, they can't change either. Adding a row about somebody else is still possible, but not
  naming that person's manager.
- A real request that doesn't say who is asking sees nobody's data. Tests that don't say it see everything.
- Steps of a process are not limited: they often work on somebody else's data, such as a new employee's, and
  the areas approved them.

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
