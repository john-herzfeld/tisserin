# Tisserin

Visual workflows for the agents and tools you already have.

Tisserin (French for the weaver bird, which builds its nests in colonies) connects **what starts something** (a schedule, a webhook, a Grafana alert) to **what does the work** (your agents, your scripts, your APIs). You draw the workflow in the browser; an engine runs it, on one machine or on many. Your tools are set up in the browser, or in environment variables, and an action with its own fields is a small YAML file: there is no code to write.

![A GitHub issue and a prompt go to an agent, whose answer becomes a comment](docs/editor.png)

## Start

```sh
mkdir -p tisserin/plugins && cd tisserin
curl -fsSL https://raw.githubusercontent.com/john-herzfeld/tisserin/main/docker-compose.yml -o docker-compose.yml
docker compose up -d
```

Open <http://localhost:7474> and choose a password. The page asks for a code, so that nobody else can do it first: `docker compose logs web` shows it.

There is no file to write. Everything is set up in **Settings**: who comes in, your tools, your connections, your secrets. To try it, add a **Button**, a **Prompt** and a **Preview**, connect them, press ▶.

The image is `ghcr.io/john-herzfeld/tisserin`, for amd64 and arm64. To change version, write `TISSERIN_VERSION=…` in a `.env` file, then `docker compose up -d`. To build it from the code, see [CONTRIBUTING.md](CONTRIBUTING.md).

## Bring your own tools

The **Settings** page adds, tries and changes actions, signals, calendars, databases, connections, sign-in and secrets. Every engine and worker follows within seconds, without a restart.

All of it can also be written in a `.env` file, next to `docker-compose.yml`: see [.env.example](.env.example). Run `docker compose up -d` after a change. The examples below are written this way.

- What the environment holds is copied to the database, encrypted, the first time it is seen. From then on the page decides: a value changed in the environment is ignored, and named in the log.
- A secret is never shown again, and has to be typed again when its address changes.
- A step that has not started yet uses the new settings, even in a run already going.
- Commands, plug-ins and the topics of the answers stay in the environment: whoever signs in cannot choose what runs on your machine. So do the port, the version and the database of Tisserin.
- Two keys are made at the first start, in the volumes `keys` and `worker-keys`. Lose them, and the settings or the secrets cannot be read any more: keep a copy with your other secrets, not with the backups of the database. You can also choose them, with `TISSERIN_KEY` and `TISSERIN_WORKER_KEY`.

### Actions

```sh
TISSERIN_ACTION_CLAUDE_ASK=claude -p
TISSERIN_ACTION_NTFY_SEND=https://ntfy.example.com/{{channel}} | Authorization: Bearer secret
TISSERIN_ACTION_GITHUB_COMMENT=gh issue comment {{number}} --repo {{repo}} --body {{text}}
```

An **action** does one thing in an application: `GITHUB_COMMENT` is shown as GitHub, then Comment. It gets a text, and what it answers goes to the next node. It can be:

| Value | What happens |
| --- | --- |
| a command | The text arrives on standard input, and the answer is standard output. An exit code other than 0 is a failure. There is no shell: use `sh -c '…'` if you need one. |
| an address | A `POST` with the JSON below. Headers come after ` \| `. |
| `kafka:<topic>` | The same JSON, sent to a topic. |

Each `{{name}}` becomes a field of the node: type its value, or let a cable bring it. Left empty, it takes the field of the same name from what started the workflow, then its default if you wrote `{{name=default}}`. Write `{{start:datetime}}` for a date and time: it is chosen in a calendar, and checked before the action starts. In a command, a value is always a single argument, never a piece of shell. **Do not put a `{{name}}` inside `sh -c '…'`**: there it would become code.

A command runs in the [worker](#one-or-many). With Docker, add the programs you need to its image, in a `docker-compose.override.yml` next to `docker-compose.yml`, then `docker compose up -d --build`:

```yaml
services:
  worker:
    image: tisserin-worker
    build:
      dockerfile_inline: |
        FROM ghcr.io/john-herzfeld/tisserin:0.2.0
        USER root
        RUN apt-get update && apt-get install -y nodejs npm && npm install -g @anthropic-ai/claude-code
        USER tisserin
```

The keys these programs expect (`ANTHROPIC_API_KEY`, `GH_TOKEN`…) go in `.env` too. Or run Tisserin [without Docker](#without-docker) to use the programs of your computer. From a container, your computer is `host.docker.internal`.

### Plug-ins

An action with its own fields is a file in `plugins/`, read at start. It only describes a call: what needs code goes in your own service, or in a command. `plugins/tickets.yaml`:

```yaml
name: New ticket
fields:
  team: {label: Team, type: checkboxes, choices: {ops: Operations, dev: Development}}
  level: {label: Level, type: choice, choices: [low, high], default: low}
  title: {label: Title, empty: first line}
call:
  url: https://tickets.example.com/api/new
  headers: {Authorization: "Bearer ${TOKEN}"}
  json: {title: "{{title}}", teams: "{{team}}", level: "{{level}}", body: "{{text}}"}
output: text
```

- **fields**: a `text` or `datetime` field is typed in the node or brought by a cable; `choice` and `checkboxes` take their `choices`. A field must be set, unless it has a `default` or is `optional: true`. With `empty: first line`, a field left empty takes the first line of the text, which then leaves the text.
- **call**: a `url`, with `method` (POST, PUT or PATCH), `headers` and `json`; without `json`, the tool receives [the usual one](#what-a-tool-receives-over-http). Or a `command`, with `env`. `{{name}}` is a field, `{{text}}` the text that arrives, `{{id}}` and `{{at}}` the step and the time. Checkboxes alone in a value make a list.
- **icon**: how the node looks: `action`, `mail`, `message`, `alert`, `calendar`, `note` or `search`.
- **output**: `answer`, what the tool answers, or `text`, to let the text go on.
- `${TOKEN}` is `TISSERIN_PLUGIN_TICKETS_TOKEN` in `.env`. A plug-in reads no other variable, so a file can be shared, and one you were given cannot take your other secrets. Still read it first: it receives the text of your workflows, and a command runs in your workers.

A file that is badly written is left out, and the list of workflows says why.

### Email

With `SMTP_HOST` and `SMTP_FROM`, an **Actionable** can be an Email, sent by any SMTP server: addresses separated by commas, a subject (the first line of the text when it is empty), and the text, in Markdown. The text then goes on to the next node. `SMTP_ALLOWED` limits who can be written to.

### What a tool receives over HTTP

```json
{"id": "6f1c…:a1", "action": "github.comment", "text": "…", "params": {}, "at": "2027-01-05T09:00:00+00:00", "callback": "http://localhost:7474/api/finished"}
```

The tool answers either:

- **now**: plain text, or `{"result": "…", "url": "https://…"}`, or `{"error": "…"}`. `url` is where to see the work: the editor links to it.
- **later**: status `202`, then a `POST` to `callback` with `{"id": "6f1c…:a1", "result": "…"}`, within 24 hours. An answer that comes after a failure resumes the workflow where it stopped.

`id` is also in the `Idempotency-Key` header. A tool that cannot be reached, or answers `503`, is asked again for 10 minutes.

### Any HTTP API

An **Actionable** set to *HTTP* sends a request to any address. The address, each header, the body and the part of the answer to keep can be typed, or brought by a cable: plug a **JSON** node on *Body*, for example. The request leaves once every cable has brought its data; it is not sent when something it was to hold will not come.

- `{{name}}`, in what you type, adds a socket: `{"model": "{{model}}", "input": "{{text}}"}` has a *Model* and a *Text*. Left empty, it takes the field of the same name from what started the workflow, or its default, `{{name=default}}`. In a JSON, a value between quotes is escaped.
- **Keep** is a path in the answer: `id`, `choices.0.message.content`. Empty, everything goes on.
- **Later, by callback** is for a service that says it will answer, then calls back. Put `{{id}}` in the body: Tisserin replaces it, and the service sends it back to `POST /api/finished` with its answer, within 24 hours: `{"id": "…", "status": "done", "result": "…"}`, or `"status": "failed"` and an `error`. *Keep* reads this message.

**Tokens.** Do not type one in a header: whoever opens the workflow, or its export, would read it. Add it in **Settings, Access, Secrets**, with its address. The workers add it to what is sent to this address or under it, and nowhere else.

It is locked with a key that only the workers can undo: neither the editor, nor the API, nor a copy of the database can give it back. An export does not hold it. `TISSERIN_HTTP_OFFICE=https://agents.example.com/sessions | Authorization: Bearer secret`, in a `worker.env` next to `.env`, does the same.

### Your agents

An agent is an HTTP request like any other: draw it once, and save it as a group to use it everywhere. For a server that takes `{"id", "agent", "text"}` and calls back when it is done: an *Agent* and a *Text* input, an **HTTP** node set to *Later, by callback*, an *Answer* output. When its address changes, you change the group. An agent that is a command, such as `claude -p`, is an [action](#actions).

`TISSERIN_AGENT_<NAME>`, which declared agents one by one, is deprecated: those you have still work and still show in the editor, but no new one can be added there.

### Signals

```sh
TISSERIN_SIGNAL_GITHUB_ISSUE=number=issue.number, title=issue.title, author=issue.user.login, text=issue.body
```

declares `POST /api/signals/github.issue`. Point any webhook at it: the node has a button that copies its address. The fields are read in the JSON it sends; they can be filtered, and used as `{{number}}` in later nodes. `text` is what the next node gets; without it, the whole JSON.

Names in `grafana.` are kept for alerts: choose another one, such as `infra.alert`.

The same event sent twice starts nothing the second time: it is known by its `id` field if you declare one, or by the `Idempotency-Key` or `X-GitHub-Delivery` header.

### Grafana, Loki, Prometheus

Each one adds its choices when its address is set: **Alert** in a Trigger finds the rules that exist in Grafana, **Metric** in a Source the metrics that exist in Prometheus, **Logs** what writes in Loki. Type a part of a name to read all the sources that hold it with one node; *Errors* keeps the lines that say so, and *Count per source* gives a number for each one instead of the last 200 lines.

For alerts to arrive, add a contact point of type *Webhook* in Grafana with the address `https://<tisserin>/api/alerts`, and *Bearer* / your token as authorization. Alertmanager can use the same address.

### Notes and groups

A **Note** is a text on the graph, or a frame around some nodes: it changes nothing to a run. Select nodes and press **Group** to use them elsewhere; a trigger stays outside. Groups are in the add menu:

- **linked**, it is a single node that follows the group: a change goes to every workflow that links it, and runs in progress end as they began. A change that would stop a workflow that is on is refused. *Unlink* puts its nodes instead, for good;
- **copied**, its nodes are yours, and follow nothing.

The settings of a linked group are the same everywhere. What changes from one workflow to another comes through an **Input**; **Output** gives what leaves. A group holds neither a trigger, another group, nor a called workflow.

### When a workflow ends

A **Trigger** set to *Workflow* waits for the end of another workflow. *Finished* leaves at every end, *Succeeded* when all went well: the next node gets the last result, or the error. *Failed* leaves at the first failure, *Works again* at the first run that succeeds after it: ten failures in a row send one message, ready to be sent. Set to *Any workflow*, it only has these two. The next nodes know `{{workflow}}`, `{{status}}` (`succeeded` or `failed`), `{{step}}`, `{{error}}`, `{{url}}` and `{{run}}`.

**Retry the run**, an Actionable, does again what failed in the run that started this workflow, which then goes on from there: *Workflow failed → an agent repairs → Retry the run*. It does it once for each run, so that nothing goes round in circles. A step that had done half of its work, a mail already sent for example, may do it twice.

Only enabled workflows are watched, and a workflow never watches itself. If the engine, the workers or the database stop, nothing can leave: watch `/metrics` from elsewhere.

### Workflows that call others

A workflow with an **In** is made to be called: nothing else starts it, and it has no switch. It can be called as soon as it is complete. Name its **In** and **Out**: they are the sockets of the node that calls it, found in the add menu under *Workflows*. With several In, the one whose cable starts something starts the workflow; the others bring data.

The node waits for the end. What reaches an Out leaves by the socket of that name; *Failed* leaves with the error, and without a cable there, the workflow that calls fails too. Each call is a run of its own, with its history: retried there, by hand or by **Retry the run**, the workflow that called it goes on. *Any workflow* hears of such a failure once, from the workflow where it happened.

A called workflow can call another, but never itself, even through another. What is used cannot be deleted, nor saved in a way that would stop a workflow that is on.

A group or a called workflow? A group is a handful of nodes that run inside yours; a called workflow runs apart.

### Kafka

Kafka is optional. With `KAFKA_BOOTSTRAP`, a **Trigger** set to Kafka starts a workflow with every message of a topic you already have. Choose the topic, then the fields to read in its messages: `order_id` at `order.id` becomes `{{order_id}}` in the nodes that follow. The next node receives the whole message, or the field you name `text`.

Tisserin reads a topic while an enabled workflow uses it, from the messages that arrive after it is enabled. What goes in the topic, and how much, is up to you: **each message is a run**. An **If** node sorts what is left. Whoever can open the editor can read the last message of any topic this address gives access to.

Signals are also read from `tisserin.signals.<app>.<what-happened>`, and answers from `tisserin.finished`, in the same formats.

Tools that already speak over Kafka keep their own topics and words:

```sh
KAFKA_SIGNALS=signals.                    # signals.<app>.<what-happened>
TISSERIN_ACTION_REVIEW_ASK=kafka:sessions.requested | prompt={{text}}, origin={{id}}
TISSERIN_ANSWER_SESSIONS=kafka:sessions.finished | id={{origin}}, url=https://sessions.example.com/{{session_id}}
```

Alerts can come this way too: declare `TISSERIN_SIGNAL_GRAFANA_ALERT` with at least `status` (firing or resolved), `rule` (its uid), `title` and `folder`.

### Calendars

```sh
TISSERIN_CALENDAR_TEAM=https://cloud.example.com/remote.php/dav/calendars/bot/team/ | Authorization: Basic …
TISSERIN_CALENDAR_HOLIDAYS=https://calendar.example.com/holidays.ics
```

Any CalDAV calendar (Nextcloud, Radicale, Fastmail…), or any address that gives an iCalendar file. A **Trigger** set to a calendar event starts at each occurrence of an event, of a category, or of a whole calendar: at its start, some time before, or at its end. Move an event, and the run moves; delete an occurrence, and it is skipped. The next node gets a text with everything the event says, and `{{title}}`, `{{category}}`, `{{place}}`, `{{start}}`, `{{end}}`, `{{calendar}}`, `{{guests}}`, `{{url}}` and `{{description}}` are known.

Calendars are only read, every minute. When one does not answer, the events already known still start. To write in a calendar, declare an action.

**Whoever can write in a calendar can start the workflows that wait for it, with any text.**

### Names

An application of several words ends with two underscores: `TISSERIN_SIGNAL_ISSUE_BOARD__ISSUE_CHANGED` is `issue-board.issue-changed`. A signal is shown under this name, which is also its topic. `TISSERIN_NAMES=issue-board=GitHub, qa=QA Expert` sets what the editor shows for agents, actions and calendars.

### Accounts

People can sign in with the accounts they already have (Authentik, Keycloak, Entra ID, Google, Okta…: any OpenID Connect provider). Register a confidential client there, with the redirect address `https://<tisserin>/api/login/callback`, then fill in **Settings, Access, Company accounts**. The service is asked before anything is saved, and the password still opens Tisserin when it is down. Or:

```sh
TISSERIN_PUBLIC_URL=https://tisserin.example.com
TISSERIN_OIDC_ISSUER=https://id.example.com
TISSERIN_OIDC_CLIENT_ID=tisserin
TISSERIN_OIDC_CLIENT_SECRET=…
TISSERIN_OIDC_USERS=ana@example.com, @example.org, bob
```

The last one lists who may enter: an address, a whole domain, a user name, or `*` for everyone the provider lets through. An address only counts when the provider says it is verified. Use a user name only if people cannot choose their own. A session ends after 30 days without use, or when its entry is removed from the list. Everyone who enters has the same rights.

`TISSERIN_TOKEN`, in the environment, still works next to them, for scripts. Applications need [a token](#security).

### Databases

```sh
TISSERIN_DATABASE_SHOP=postgresql://tisserin:password@db.example.com:5432/shop
TISSERIN_DATABASE_CRM=mysql://tisserin:password@crm.example.com/crm | write
```

PostgreSQL, MySQL and MariaDB. The nodes are the same for all of them; only the SQL you write is that of your database. In the address, encode the special characters of the password (`@` is `%40`).

- **Read** (a Source) gives the rows as a JSON list. It cannot change anything: the server refuses. 1,000 rows and 30 seconds at most: beyond, the node fails and says so.
- **Write** (an Actionable) gives the number of rows changed, or the rows of a `RETURNING`. It is only offered with `| write`.
- **New rows** (a Trigger) looks at a table every minute, or less often, and starts with the rows added since. The table needs a numbered key, or else a date set when a row is added. What was there before the workflow was turned on starts nothing, nor does a row that changes. After three looks that fail, the workflow fails, once.

Each `:name` in a query becomes a field of the node: type its value, or let a cable bring it. Left empty, it takes the field of the same name from what started the workflow. A value never becomes a piece of SQL.

Give Tisserin its own account, with only the rights it needs: **whoever signs in can read all that this account can read.**

## The nodes

A node does one thing. Richer behaviour comes from connecting several.

| Family | Nodes |
| --- | --- |
| Connect | **Trigger** (when: a schedule, a date, a button you press, a calendar event, a signal you declared, an alert, a Kafka message, new rows in a database), **Source** (read: a metric, logs, a database), **Actionable** (do: an [HTTP request](#any-http-api), an email, a change in a database, a plug-in, or an action you declared). Choose in the node which one it is: its settings follow. What you declare finds its place there by itself |
| Write | **Prompt** (**Share this prompt…** gives it a name for other workflows: edited once, it changes in all of them), **Text**, **JSON**, **Schema** (the keys you expect in an answer, as a table; it gives a JSON Schema, that a Union puts with your prompt. **Share this schema…** gives it a name for other workflows: edited once, it changes in all of them, with the Key Values that read a renamed key), **Note** |
| Flow | **If** (sends the data to one of two sides), **For Each** (starts what follows once for each item of a JSON list), **Collect** (puts back together what comes out of a For Each, or all that arrives in 15 minutes, an hour…, or until a trigger of your choice), **Union** (several texts into one, a line after the other, prompts first), **Preview** (shows what went through in the last run, and lets it go on), **In** and **Out** (of a workflow that [others call](#workflows-that-call-others)) |
| Values | **Integer**, **Math**, **Bool** (when it is triggered: `1` if there is something in its data, `0` if nothing came or it is empty: `null`, `[]`, `{}`; any text is something, `false` too), **Key Value** (gets, sets or removes a key of a JSON, `customer.name` for example), **To JSON** (an object, from keys and values typed or brought by a cable) |
| Text | **Split** (one piece, or all as a JSON list), **Strip** (what surrounds a text), **Replace**, **Contains** (`true` or `false`), **Length** (characters, words or lines), **Count** (how many times a text appears). `\n` and `\t` can be typed for a line break and a tab |
| Groups | Your [groups of nodes](#notes-and-groups), linked or copied |
| Workflows | Those that can be [called](#workflows-that-call-others) |

Three kinds of cable: *data trigger* starts a node and brings it data, *trigger* only starts it, *data* only brings data. A node starts once for each cable that reaches it; use a **Union** to wait for several. A cable used several times in the last run says so: ×15.

`Split → For Each → If → Collect` keeps the items of a list that meet a condition: those the If stops are left out. When no item is left, nothing after the Collect starts. An agent after a For Each runs once per item: there is no limit unless you choose one on the node, which then fails beyond.

A **Collect** that waits for a trigger has a second input, *Collect now*: alerts on one side, a schedule at 18:00 on the other, and the agent gets the alerts of the day in one text. When nothing has arrived, nothing starts.

A node can be turned off (⏻, or `M`): it does nothing, and lets through what it gets. An agent that is off passes its input on, an If lets everything through its true side, and a start starts nothing.

`Shift+A` or a right click adds a node, `Shift+D` duplicates, `X` deletes, `Ctrl+S` saves. `Ctrl+Z` undoes, `Ctrl+Shift+Z` does again. **Tidy up** places all the nodes from left to right. On a phone, touch a node to set it.

## Security

**Whoever can edit a workflow can run your agents and actions with any text.** Treat access to Tisserin like access to these tools.

- With Docker, nobody comes in before a password is chosen. Without it, and as long as there is no password, token or [account](#accounts), Tisserin only answers to this computer.
- Before opening it to a network, put it behind HTTPS.
- Password forgotten? `docker compose exec web python -m tisserin password` chooses another one.
- Give each application its own token, in **Settings, Access**: it can send signals, alerts and answers, not open the editor, and is revoked alone. `TISSERIN_WEBHOOK_TOKEN` is one for all of them. It goes in `Authorization: Bearer …`, or in `?token=…` for those that only take an address.
- An HTTP node reaches any address its workers can, those of your network included, with the secrets kept for it.
- What a signal brings (the text of an issue, for example) is written by strangers. An agent that reads it can be tricked: give it only the rights it needs.

## One or many

Tisserin is three programs that only share a PostgreSQL database. There is one way to run it: one of each to begin with, more when needed.

| | What it does | Add some when |
| --- | --- | --- |
| `web` | The editor, the API, and what arrives: webhooks, answers, Kafka | many people use it |
| `engine` | Makes the workflows go from node to node. It never talks to the outside | `tisserin_inbox` stays high |
| `worker` | What the workflows ask for: agents, actions, emails, metrics, logs, calendars, databases. It knows nothing of workflows | `tisserin_tasks{status="waiting"}` stays high |

```sh
docker compose up -d --scale worker=5 --scale engine=2
```

With Kubernetes, make a Deployment for each, from the same image and the same variables, `TISSERIN_KEY` included, and `TISSERIN_WORKER_KEY` for the workers only: `python -m tisserin web`, `engine`, `worker`. Several `web` need a load balancer in front of them (with Compose, remove the published port). Their probe is `/healthz`; that of the others, `python -m tisserin health`. Give the workers a `terminationGracePeriodSeconds` of 30.

Workflows take turns: a loop that asks for a thousand agents uses all the workers when they are free, and lets the others through.

Any of them can stop at any time:

- Asked to stop, a worker takes nothing more and has 20 seconds to end what it is doing.
- When one dies, the others notice in less than a minute. Readings and Kafka messages are done again; a command, a call or an email fails, since it may have done half of its work.
- A run that brings three engines down is given up, and marked as failed.

Each worker does `TISSERIN_WORKERS` things at a time. Each program holds up to 6 connections to PostgreSQL: with many of them, raise its `max_connections`.

## Without Docker

You need Python 3.12+, Node.js 24 to build the editor, and PostgreSQL.

```sh
(cd web && npm ci && npm run build) && cp -r web/dist tisserin/static
pip install .            # or '.[kafka]'
export DATABASE_URL=postgresql://user:password@localhost/tisserin TISSERIN_ACTION_TEXT_ECHO=cat
tisserin engine & tisserin worker & tisserin web
```

## From a terminal

`tisserin workflows` lists them, `tisserin schedule "Weekly review" --cron "0 9 * * 1"` changes when one runs: an agent can use it to set its own rhythm, from once a day to once a month. With Docker: `docker compose exec web python -m tisserin workflows`.

## Move a workflow

**Export** saves a workflow in a JSON file, **Import** creates one from it, off. The file holds your prompts and the names of your tools, not their settings.

## Good to know

- Times follow `TISSERIN_TIMEZONE`. After an outage, a missed time runs once.
- Signals are kept for 30 days. **Retry** in the runs does again only what failed at a node, with the same input, and the run goes on from there. Runs are kept for 90 (`TISSERIN_KEEP_DAYS`), and the last 20 of each workflow always are. ▶ on a signal replays the last one received.
- `/metrics` can be read by Prometheus: runs, signals, what waits, and how many engines and workers are alive.

## License

[Apache 2.0](LICENSE)
