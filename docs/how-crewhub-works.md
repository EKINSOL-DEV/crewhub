# How crewhub-loops works now (7 October 2026, CLI-first)

On a server the web never operates the machine (the desktop app does a short fixed list on the owner's click: `docs/cli-user-guide.md`). People work in the web; agents live in herdr panes and are started with the
`crewhub` CLI; the API in the middle only records and routes.

```mermaid
flowchart LR
  owner(["Owner and members"])

  subgraph web["Web app"]
    direction TB
    board["Board, tickets, chat"]
    card["Confirm card"]
    list["Agents: read-only list, keys"]
  end

  subgraph stack["The stack"]
    direction TB
    api["API"]
    db[("SQLite")]
    api --- db
  end

  subgraph machine["The machine: herdr panes"]
    direction TB
    postman["postman"]
    clead["crewhub lead"]
    lead["Project leads"]
    workers["Workers"]
    watch["lane-watch, team probe"]
  end

  owner --> board
  owner -- "click" --> card
  board --> api
  card --> api
  list --> api

  api -- "delivery" --> postman
  postman -- "one line in the pane" --> lead
  clead -- "crewhub lead new" --> lead
  lead -- "crewhub agent start --worker" --> workers
  lead -- "crewhub CLI, its own key" --> api
  workers -- "crewhub CLI, builder key" --> api
  watch -- "what really runs" --> api
```

## In words

1. **People** use the web: projects, the board, tickets, comments, chat with a lead.
2. **A ticket or a message for an agent becomes a delivery.** The postman types one line into that agent's herdr
   pane; the agent reads the ticket with the CLI and answers with the CLI.
3. **Agents are started on the machine, never from the web.** The crewhub lead starts a project lead with
   `crewhub lead new` (after the owner's chat line and the owner's click on the confirm card); a lead starts its
   own workers with `crewhub agent start --worker`. A start is proven by the agent's own `crewhub me`.
4. **Keys.** Every agent has its own key and reads only its own file; workers share the read-only builder key; the
   crewhub lead also has an admin key for starting leads. The owner sees and revokes keys in Settings > Agents.
5. **What an agent asks for you waits for your click.** A card in the chat says who asks, what, on whom:
   Confirm or Decline. It also says what is so now and what will change. A name or text that somebody chose stands
   on a line of its own; a long one is cut short and can be opened.
   What you confirmed counts for one hour and only as long as nothing changes about it. Until it is used it
   stays in the chat, and you can withdraw it there.
6. **A lead that is gone** is started again with `crewhub lead start` (by hand, or by `crewhub host watch` after the
   owner's request).
7. **Watching.** lane-watch and the team probe tell the API what really runs in herdr; the web shows it.
8. **Deploys** are done by the host operator with a snapshot and a rollback path; the nightly check runs lint,
   typecheck, the build, the guards and the in-memory tests.

Gone since 6 October: the executor, its helper and units, the agent actions (create, restart, switch, rename from
the web) and their recovery screens.
