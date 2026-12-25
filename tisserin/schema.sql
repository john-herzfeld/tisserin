CREATE TABLE IF NOT EXISTS workflows (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL,
    -- All the engine runs, and nothing else: {"nodes": [{id, type, value, params, wait}],
    -- "edges": [{source, output, target, input}]}, without default values. See graph.py.
    graph jsonb NOT NULL DEFAULT '{"nodes": [], "edges": []}',
    -- For the editor only: {node: {x, y, collapsed}}.
    layout jsonb NOT NULL DEFAULT '{}',
    enabled boolean NOT NULL DEFAULT false,
    -- Goes up at every save: two tabs do not overwrite each other.
    version int NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    deleted_at timestamptz
);

-- The starts of the enabled workflows. value: that of the node, or the output of an alert (firing, resolved).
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
    -- waiting (a union), skipped (stopped by an "if"), queued, sent (the tool has it), done, failed
    status text NOT NULL,
    -- The tool answers later, by itself: a restart does not interrupt it.
    remote boolean NOT NULL DEFAULT false,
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
-- A tool that could not be reached: when to ask it again.
ALTER TABLE steps ADD COLUMN IF NOT EXISTS retry_at timestamptz;
-- The output an "if" took: true or false.
ALTER TABLE steps ADD COLUMN IF NOT EXISTS branch text NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS steps_open ON steps (status) WHERE status IN ('queued', 'sent');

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
    read_at timestamptz NOT NULL
);
