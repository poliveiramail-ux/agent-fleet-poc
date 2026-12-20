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

1. The person enters their name and work email (prototype: no login yet). Conversations are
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
