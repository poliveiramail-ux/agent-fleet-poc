# Processes

A process is a set of agents and skills that follow a defined sequence. In the portal, the
**Processes** menu lets anyone describe one in a chat and see what it needs.

You describe a process and get a proposal, accept it (which creates the new agents and skills as drafts
and gathers what is missing), move the whole process to testing, and run it there step by step. When the tests went as expected and each
area approved, the process goes to production and takes real requests.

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

Before creating anything, it makes the same [check for overlaps and contradictions](criar-sem-codigo.md) as the creator: each new
agent and skill is compared, by its card, with every existing one and with the others of the process. If something has
to be resolved, nothing is created and the page says what: correct it in the chat, or tell the assistant that you want to
keep it as it is, and why.

- An agent that already exists is never changed: what it lacks comes in a new skill.
- You can still change the process in the chat. If the steps, agents or skills change, the proposal has
  to be accepted again: only what changed is written again, what is no longer part of the process is
  retired, and nothing of the process runs in testing until everything is ready.
- Deleting the process retires the agents and skills it created that never went to production. A process in production has to be taken out of it first.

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
An agent of a process that isn't in production yet can't be approved on its own, because a process goes to production as a whole.

## Run it in testing

On the page of a process in testing, choose a test case or write a request, and click **Run in testing**. Use
invented data. Several runs can be going at the same time, and each one keeps the steps as they were when it started.

- **Order.** The platform starts a step when all the steps before it are done; steps that don't depend on each other
  run together. Only the platform starts a step. An agent of the process can ask another for help, but one that is
  asked for help can't change data: that is only possible in its own step.
- **Who does it.** The step goes over A2A straight to the agent in the proposal, by its card in the registry. If
  it is no longer there, the step goes to the area's main agent, which looks for another. If there is none, it waits for the process owner.
- **Nothing is written.** Tools that change data and emails are simulated, also in agents that are already in production.
  This covers the tools of the catalogue; an agent with hand-written tools (`tools.py`) has to protect them itself.

The run pauses when it needs someone. It shows on its page and in **Pending**:

| Status of the step | What a person does |
|---|---|
| Waiting for a person | approves it or confirms it is done, or refuses with a reason |
| Waiting for an answer | writes the answer the agent is waiting for: the candidate's reply to an email, or something missing from the request, such as someone's email |
| To check | the agent didn't say if it finished: finish it by hand, try again or go back |
| Failed, after the platform tried again by itself | try again, finish it by hand or go back to an earlier step |
| Refused | go back to an earlier step, or stop the run |

If the process says where a refusal goes back to, that step is repeated with the reason, and so is everything after it. The decision only counts for what the person saw: if
the step changed in the meantime, the platform asks them to look again. There is no login yet, so the name typed isn't verified.

### Deadlines and notices

Notices are in the portal, never by email. For a step that waits for someone and has a deadline, **Pending** shows:

1. a **Reminder**, at half of the deadline;
2. **Overdue**, when the deadline passes: the area's substitute (column `suplente` of the approvers Sheet) is called too, or the process owner if there is none;
3. half of the deadline later, the process owner is called too.

Nothing is ever approved for lack of an answer. The platform understands deadlines such as "2 dias úteis", "48 horas" or
"1 week". Any other text ("the legal deadline") is only shown, without notices. Working days are Monday to Friday, without
Portugal's national public holidays; municipal holidays are not taken out. In testing, **Skip ahead to the next notice** passes the time for that step.

### Failures

When a call to an agent fails, the platform tries up to 3 times in all; when the agent itself says it failed, 2. Each new
attempt tells the agent what happened and to check first what was already done. Then a person decides. An agent that is
gone from the registry isn't tried again. To see this happen, choose **Simulate a failure in** when you start a run.

An agent that says a step is done, or is waiting for a reply, when no tool changed or sent anything is asked once more. If it still did
nothing, the step waits for a person to check. The platform goes by the tools that ran, not by what the agent says.

### Stopping halfway

When a run is stopped, each step that was done or started asks if it was undone or stays as it is, and the process owner
has a line in Pending until all are answered. The platform records the answer: it doesn't undo anything by itself.

### Test cases

In a run that comes from a test case, say if it went **As expected**; you can also do it while it is paused. The page of the process
shows the last verdict of each case. Changing the steps of the process, or any agent or skill that does them, clears the verdicts.

### If an agent of the process is retired

Before retiring an agent or skill, the portal lists the processes that use it. Afterwards the process owner has a
line in Pending to choose who does those steps. Until then they go to the area's main agent.

### After a restart

A run survives a restart of the portal: a step that was running is requested again, with the warning to check first what was
already done. Each run is a file in `execucoes/` (not in Git). Test runs are deleted with their process. The code is in `fleet/execucao.py`.

## Go to production

With all the test cases **As expected** for the current steps and agents, the page of the process lists what each area has to
approve: its new agents and skills, and its main agent if it is new. Each one's own test questions must also be marked right.
The approver of the area (approvers Sheet) types their name and clicks **Approve**. The approvals show up in **Pending**.

- With the last approval everything goes to production at the same time. The new agents are born with the same references as in testing.
- If anything changes before that, the approvals given are no longer valid.
- If the process has nothing new, only the owner area approves.
- References between agents, even across areas, don't need an approval.
- An agent the process uses but didn't create must have its current version in production already.

### Real requests

A request can start in three ways. All of them run the approved version:

- **By chat or email.** The process is on the A2A card of the main agent of its owner area, so the reception finds the area by it. When someone clearly
  asks for the process to be done, the main agent starts it and gives them its number (`proc-...`). With the number they can ask how it is going;
  only the person who made the request gets an answer.
- **In the portal**, with **Start a real request**, on the page of the process.

People are recognised by their email, never by their name, because two people can have the same one. A real request needs the email of who makes it, and an agent that
only has the name of someone asks for the email before it looks up or changes their data. The same goes for a request about someone else that doesn't
say who it is ("holidays for a colleague"): the agent asks, and doesn't go on with the data of who made the request.
`scripts/ensaiar_para_quem.py` tries this with the real model: run it after changing the text each step receives (`PEDIDO` in `fleet/execucao.py`) or the check in `fleet/travao.py`.

It works like a run in testing, with these differences:

- Only production agents answer, and what they write and send is real.
- A step that changes data or sends emails is never tried again by itself once the request reached the agent, not even after a restart of the portal:
  it may already be done, so a person checks and decides. The other steps are tried again as in testing.
- When an earlier step is repeated, the steps after it are told what they had already done, so that they correct it instead of doing it twice.
- Stopping a request doesn't undo anything. The platform asks, step by step, what was undone.

### Nothing before the approval

When a person has to approve something, the platform checks every action that changes data or sends emails before it happens:

- **Outside the process.** An agent or skill created for the process only changes data or sends emails inside a request of that process. Other agents still find
  it and ask it questions, but someone who writes to the inbox can't get the action done without the approval. Agents that already existed keep doing what they did.
- **Ahead of time.** In a step, an agent can't do what a later step does while an approval is missing, even if it has the tool. When both steps use the
  same tool, for example to send two different emails, the model is asked which step the action belongs to, and without a clear answer it isn't done.

Before a step looks up a person by email in a Sheet, the platform also asks the model, apart from everything else, whether the request is for someone else
who hasn't been identified. If so, nothing is read, and the agent asks who it is. The text of the step says the same, but wasn't enough on its own.

What was stopped is in Monitoring, as *Stopped by the platform*. This also applies in testing. The code is in `fleet/travao.py`.

There is no login: the names typed are not verified, so anyone who can open the portal can start a real request, decide a step or approve.

### Emails of a request

Emails sent by a step carry the number of the request, in the subject (new emails) or at the end of the text (replies). When the reply arrives in the HR inbox, it goes back to that request and
answers the step that is waiting for it, instead of opening another one.

- It only counts if it comes from the person who made the request, or from someone the request wrote to. Other emails with the number are handled as
  new ones. The sender's address is what the email says: it isn't proof of who wrote it.
- An automatic reply ("I'm on holiday"), or an email that no step is waiting for, is shown on the page of the request and in Pending for a person to read.
- Attachments aren't read. The step gets their names, and the files stay in the inbox.
- Emails sent from the inbox's own address are ignored, so that the platform never answers itself.
- The inbox is only watched while some production agent has the `email_novo` trigger.

The person who made the request isn't told when it ends, unless the process has a step for that.

### Changes

- **To the process.** The new version has to be accepted, tested and approved like the first. Until then the approved one keeps taking requests, and the ones already started
  finish with the steps they started with. Agents that are no longer part of it are retired when the new version goes to production, unless another process uses them.
- **To an agent or skill it uses.** The approved version keeps working. The new one can only be approved after all the test cases of every process
  that uses it went as expected with it. Run them on the page of the process, under **Test it again**.
- **Taking it out.** **Take out of production** stops new requests; the approver of the owner area does it. The ones already started go on, and the agents stay in production.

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
`fleet/entradas.py` (requests and replies from chat and email, left in `entradas/` for the portal), `fleet/arquiteto.py` (assistant), `fleet/redator.py` (writes the definitions) and `fleet/construcao.py` (accept, requirements, move to testing, approve). The assistant only has read-only tools and the one
that saves the proposal. It uses the creator's model (`FLEET_CRIADOR_MODEL`).
