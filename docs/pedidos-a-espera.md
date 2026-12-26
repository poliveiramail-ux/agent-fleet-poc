# Requests that wait for a person

An agent sometimes needs somebody's authorisation, information or work before it can go on. With the catalogue tool
`perguntar_esperar` it records its questions, tells the requester the number of the request and until when it waits, and ends.
Nothing keeps running while the person thinks.

**For now the answer is only recorded.** Calling the agent again, reminders, cancelling when the time is up and telling the
requester the result are the next phase.

## Asking

- The agent gives all its questions in one go. Each has a type (`autorizacao`, `informacao`, `tarefa`), what is known, and who answers:
  `manager` (of the requester, from the staff Sheet), `approver` (of the area), `requester`, or a work email.
- The request gets a number, `FER-0042`, and each question a reference, `FER-0042-1`. One person can have several requests, so
  the answer has to say which question it is for.
- Each question is emailed to the person who has to answer, with the reference in the subject.
- How long it waits is `prazo_resposta` in the agent's definition. The creator asks for it; the default is 5 working days.
- Not in a step of a process: a process has its own steps for people.

What the platform refuses, whatever the agent says (`fleet/espera.py`):

- nobody authorises their own request. Only the requester's manager or the approver of an area can authorise; without a manager in the
  staff Sheet, the approver of the area is asked;
- only people in the staff Sheet or in the approvers list are asked;
- the same agent, called twice for the same request, doesn't ask the person twice.

## Answering

| Where | How |
|---|---|
| Portal | **Pending**, *Questions waiting for an answer*: work email, then Authorise, Refuse or the answer |
| Email | reply to the email without changing the subject. The inbox reception reads it |
| Chat | a new conversation shows the questions waiting for the person; the chat reception records the answer |

- Only the email that was asked can answer, and only once.
- In email and chat the reception agent reads the message and may record several answers. Without a reference it shows the waiting
  questions and asks which one; it never guesses. The platform checks (`fleet/respostas.py`) that the reference is in the message or was
  shown before, that the recorded words are the person's, and who can answer. That a yes with a condition
  isn't an authorisation is a rule of the reception itself. The text of the email that asks is all written by the agent.
- If Google can't be reached, nothing is changed or cancelled, and the portal says so.

## Where it is kept

A Google Sheet of its own, `RH-Agentes/Dados/Pedidos-a-espera`, with the tabs `Pedidos` (one row per request) and `Perguntas` (one row
per question). Create it with `python scripts/preparar_pedidos.py`, which also saves its id for the platform. Without it, everything
is kept in `espera.json`, in the platform's folder.

Only the `mcp` service writes to it, one change at a time; the portal and the agents ask it to. Don't share the Sheet: it has requests
from several people. Rows made in tests say `sim` in the column `Teste`, and no email is sent for them.
