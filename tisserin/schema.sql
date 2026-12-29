CREATE TABLE IF NOT EXISTS workflows (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL,
    -- All the engine runs, and nothing else: {"nodes": [{id, type, value, params, wait}],
    -- "edges": [{source, output, target, input}]}, without default values. See graph.py.
    graph jsonb NOT NULL DEFAULT '{"nodes": [], "edges": []}',
    -- For the editor only: {node: {x, y, collapsed, width, height}}.
    layout jsonb NOT NULL DEFAULT '{}',
    enabled boolean NOT NULL DEFAULT false,
    -- Goes up at every save: two tabs do not overwrite each other.
    version int NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    deleted_at timestamptz
);

-- What the editor draws, when it is not what runs: with notes, or linked groups. See assembled() in graph.py.
ALTER TABLE workflows ADD COLUMN IF NOT EXISTS drawing jsonb;

-- Nodes to use again, copied or linked. A change goes to all the workflows that link the group.
CREATE TABLE IF NOT EXISTS groups (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL,
    graph jsonb NOT NULL,
    layout jsonb NOT NULL DEFAULT '{}',
    version int NOT NULL DEFAULT 1
);

-- Did its last run fail? Said once, until it works again (failures.py).
ALTER TABLE workflows ADD COLUMN IF NOT EXISTS failing boolean NOT NULL DEFAULT false;

-- The starts of the enabled workflows. value: that of the node, or the output of one that has several (firing, resolved…).
-- next_at: next time of a cron or a date (NULL: past).
CREATE TABLE IF NOT EXISTS triggers (
    workflow_id bigint NOT NULL REFERENCES workflows,
    node_id text NOT NULL,
    type text NOT NULL,
    value text NOT NULL,
    next_at timestamptz,
    PRIMARY KEY (workflow_id, node_id, value)
);
CREATE INDEX IF NOT EXISTS triggers_next ON triggers (next_at);

CREATE TABLE IF NOT EXISTS runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workflow_id bigint NOT NULL REFERENCES workflows,
    source text NOT NULL,
    -- The output of the start, for an alert: firing or resolved.
    output text NOT NULL DEFAULT '',
    -- The graph at the start: editing a workflow does not touch a run in progress.
    graph jsonb NOT NULL,
    -- What the {{names}} are worth: fields of the signal, labels of the alert.
    context jsonb NOT NULL DEFAULT '{}',
    -- running, done, failed, cancelled
    status text NOT NULL DEFAULT 'running',
    -- Workflows whose chain led here: none starts again in the same chain.
    ancestors bigint[] NOT NULL DEFAULT '{}',
    -- The end of an agent that started this run: announced twice, it starts one run.
    event text,
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    UNIQUE (workflow_id, source, event)
);
-- Done again by a workflow: once only, whatever happens next.
ALTER TABLE runs ADD COLUMN IF NOT EXISTS retried boolean NOT NULL DEFAULT false;
-- The step of another run that waits for this one, "<run>:<step>": see calls.py.
ALTER TABLE runs ADD COLUMN IF NOT EXISTS caller text;
CREATE INDEX IF NOT EXISTS runs_caller ON runs (caller, created_at DESC) WHERE caller IS NOT NULL;
CREATE INDEX IF NOT EXISTS runs_workflow ON runs (workflow_id, created_at DESC);

-- What the "collect" nodes hold until they leave. content: {text, context, ancestors, ended}.
CREATE TABLE IF NOT EXISTS held (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    workflow_id bigint NOT NULL REFERENCES workflows,
    node_id text NOT NULL,
    content jsonb NOT NULL,
    due_at timestamptz NOT NULL
);
ALTER TABLE held DROP COLUMN IF EXISTS urgent;
CREATE INDEX IF NOT EXISTS held_due ON held (due_at);

-- One step per activation: a node starts again for every cable that reaches it.
CREATE TABLE IF NOT EXISTS steps (
    run_id uuid NOT NULL REFERENCES runs ON DELETE CASCADE,
    -- The node, then node~2, node~3… when it is started several times.
    key text NOT NULL,
    node_id text NOT NULL,
    -- The step that started this one; empty for the start.
    parent text NOT NULL DEFAULT '',
    -- waiting (for its other cables), skipped (stopped by an "if"), sent (a task, or a tool that answers later), done, failed
    status text NOT NULL,
    input text NOT NULL DEFAULT '',
    output text NOT NULL DEFAULT '',
    error text NOT NULL DEFAULT '',
    -- Where to see the work of the tool, when it says so.
    url text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    sent_at timestamptz,
    finished_at timestamptz,
    PRIMARY KEY (run_id, key)
);
-- The output an "if" took: true or false.
ALTER TABLE steps ADD COLUMN IF NOT EXISTS branch text NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS steps_sent ON steps (sent_at) WHERE status = 'sent';

-- What happened, for the engines: a run to start, a signal, a message, an answer. Any engine takes the oldest; those of a same lane are
-- dealt with one after the other.
CREATE TABLE IF NOT EXISTS inbox (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind text NOT NULL,
    lane text,
    content jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS inbox_lane ON inbox (lane, id);
-- How many times an engine began each: one that brings engines down is given up.
CREATE TABLE IF NOT EXISTS tries (
    id bigint PRIMARY KEY,
    n int NOT NULL DEFAULT 1
);

-- What is to be done outside, for the workers. It says all they need: they know nothing of workflows. Gone once done.
CREATE TABLE IF NOT EXISTS tasks (
    -- "<run>:<step>": also what a tool that answers later sends back.
    id text PRIMARY KEY,
    place bigint GENERATED ALWAYS AS IDENTITY,
    run_id uuid REFERENCES runs ON DELETE CASCADE,
    -- Short, and can be done twice: a reading, a message with its id.
    light boolean NOT NULL,
    -- {tool, name, text, params, context}
    content jsonb NOT NULL,
    worker uuid,
    -- Its run was cancelled while a worker has it.
    cancelled boolean NOT NULL DEFAULT false,
    first_at timestamptz,
    retry_at timestamptz NOT NULL DEFAULT now()
);
-- Each workflow has its turn: a thousand tasks of one do not make the task of another wait.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS share text NOT NULL DEFAULT '';
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS turn bigint NOT NULL DEFAULT 0;
-- Why the tool could not be reached the last time: it is asked again.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS problem text NOT NULL DEFAULT '';
DROP INDEX IF EXISTS tasks_free;
CREATE INDEX IF NOT EXISTS tasks_next ON tasks (light, turn, place) WHERE worker IS NULL;
CREATE INDEX IF NOT EXISTS tasks_share ON tasks (light, share, turn);
CREATE INDEX IF NOT EXISTS tasks_run ON tasks (run_id);

-- The engines and the workers that are alive: they say so every few seconds.
CREATE TABLE IF NOT EXISTS processes (
    id uuid PRIMARY KEY,
    role text NOT NULL,
    host text NOT NULL,
    beat_at timestamptz NOT NULL DEFAULT now()
);

-- Before the workers: what was running in the single process stopped with it.
DO $$ BEGIN
    IF EXISTS (SELECT FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = 'steps' AND column_name = 'remote') THEN
        INSERT INTO inbox (kind, lane, content) SELECT 'answer', 'run:' || run_id, jsonb_build_object('id', run_id || ':' || key, 'status', 'failed', 'error', 'Interrupted by a restart.')
            FROM steps WHERE status = 'queued' OR status = 'sent' AND NOT remote;
        ALTER TABLE steps DROP COLUMN remote, DROP COLUMN IF EXISTS retry_at;
        DROP INDEX IF EXISTS steps_open;
    END IF;
END $$;

-- What applications announced, kept 30 days. The same id received twice starts nothing the second time.
-- workflows: how many it started.
CREATE TABLE IF NOT EXISTS signals (
    name text NOT NULL,
    id text NOT NULL,
    content jsonb NOT NULL,
    workflows int NOT NULL DEFAULT 0,
    received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (name, id)
);
CREATE INDEX IF NOT EXISTS signals_received ON signals (name, received_at DESC);

-- The topics read by the enabled workflows, and the next message to read in each partition. Forgotten when no workflow reads
-- the topic any more: it starts again with new messages.
CREATE TABLE IF NOT EXISTS places (
    topic text NOT NULL,
    partition int NOT NULL,
    next bigint NOT NULL,
    PRIMARY KEY (topic, partition)
);

-- The tables whose new rows start a workflow that is on. position: [the last value seen], NULL until the first look.
-- place: the server it was taken from. fails: looks that failed in a row.
CREATE TABLE IF NOT EXISTS watches (
    workflow_id bigint NOT NULL REFERENCES workflows,
    node_id text NOT NULL,
    base text NOT NULL,
    "table" text NOT NULL,
    "column" text NOT NULL,
    minutes int NOT NULL,
    place text NOT NULL DEFAULT '',
    position jsonb,
    asked_at timestamptz,
    fails int NOT NULL DEFAULT 0,
    PRIMARY KEY (workflow_id, node_id)
);

-- The events of the calendars, each repetition apart: what is known of them when a calendar does not answer.
CREATE TABLE IF NOT EXISTS occurrences (
    calendar text NOT NULL,
    uid text NOT NULL,
    start_at timestamptz NOT NULL,
    end_at timestamptz NOT NULL,
    -- {text, title, category, place, start, end, calendar, guests, url, description}
    content jsonb NOT NULL,
    PRIMARY KEY (calendar, uid, start_at)
);
CREATE TABLE IF NOT EXISTS calendars (
    name text PRIMARY KEY,
    read_at timestamptz
);
ALTER TABLE calendars ALTER COLUMN read_at DROP NOT NULL;
ALTER TABLE calendars ADD COLUMN IF NOT EXISTS asked_at timestamptz;
-- What it held (a fingerprint), when that was saved, and why it could not be read.
ALTER TABLE calendars ADD COLUMN IF NOT EXISTS held text NOT NULL DEFAULT '';
ALTER TABLE calendars ADD COLUMN IF NOT EXISTS saved_at timestamptz;
ALTER TABLE calendars ADD COLUMN IF NOT EXISTS problem text NOT NULL DEFAULT '';

-- The schemas several workflows share. content: as it was written, the order of its keys counts.
CREATE TABLE IF NOT EXISTS schemas (
    name text PRIMARY KEY,
    content text NOT NULL,
    version int NOT NULL DEFAULT 1
);
-- The prompts several workflows share.
CREATE TABLE IF NOT EXISTS prompts (
    name text PRIMARY KEY,
    content text NOT NULL,
    version int NOT NULL DEFAULT 1
);
-- What was saved, each time. content: NULL when it was removed.
CREATE TABLE IF NOT EXISTS changes (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind text NOT NULL,
    name text NOT NULL,
    content text,
    created_at timestamptz NOT NULL DEFAULT now()
);
-- Who saved it; empty: copied from the environment, or nobody signs in.
ALTER TABLE changes ADD COLUMN IF NOT EXISTS author text NOT NULL DEFAULT '';

-- The settings, by the name they have in the environment, encrypted (settings.py). NULL: taken away.
CREATE TABLE IF NOT EXISTS settings (
    name text PRIMARY KEY,
    value text
);

-- The tokens of the tools (access.py). Only their digest: a token is shown once.
CREATE TABLE IF NOT EXISTS tokens (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL UNIQUE,
    digest text NOT NULL UNIQUE,
    hint text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    used_at timestamptz
);
-- The secrets of the HTTP nodes (vault.py), and the public key that locks them. sealed: NULL when taken away.
CREATE TABLE IF NOT EXISTS vault (
    one boolean PRIMARY KEY DEFAULT true CHECK (one),
    public text NOT NULL
);
CREATE TABLE IF NOT EXISTS secrets (
    slug text PRIMARY KEY,
    name text NOT NULL,
    url text NOT NULL,
    headers text NOT NULL,
    lock text NOT NULL,
    sealed text
);
