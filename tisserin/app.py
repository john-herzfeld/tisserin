"""The API, under /api, and the editor, everywhere else. It runs nothing: what is asked, or arrives, goes in the inbox of the engines."""
import json
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path as File
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Path, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from psycopg import OperationalError
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from . import __version__, access, calendars, calls, config, databases, db, failures, groups, kafka, listeners, monitoring, probes, queues, settings, shared, sso, triggers
from .config import VARIABLE
from .graph import ENDS, NOW, OUTPUTS, READ, TIMES, Graph, Node, activation_errors, next_time, outer, value_error
from .i18n import LANG, MESSAGES, t
from .texts import MAX_BYTES, variables

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per address, with its parameters: they may be secret
STEPS_SHOWN = 20
COOKIE, SIGNING_IN = "tisserin", "tisserin-login"
log = logging.getLogger("tisserin")


@asynccontextmanager
async def lifespan(_: FastAPI):
    for problem in config.PLUGIN_PROBLEMS:
        log.warning("plug-in %s: %s", problem["file"], problem["text"])
    db.pool.open(wait=True)
    db.migrate()
    settings.current.begin()
    if access.is_new():
        log.warning("Setup code: %s  Open %s to choose the password.", access.setup_code(), config.PUBLIC_URL)
    follower = settings.Follower()
    follower.start()
    listening = [listeners.Listener(), listeners.Reader()]
    for listener in listening:
        listener.start()
    yield
    follower.stop()
    for listener in listening:
        listener.stopping.set()
    for listener in listening:
        listener.join(10)
    db.pool.close()


def refuse(status: int, message: str, errors: list = ()) -> HTTPException:
    return HTTPException(status, {"message": message, "errors": list(errors)})


def check_local(request: Request) -> None:
    """Without a sign-in, only this computer: neither a foreign page nor a borrowed domain name may use the browser to get in."""
    host = urlsplit(f"//{request.headers.get('host', '')}").hostname or ""
    origin = request.headers.get("origin")
    if host not in config.HOSTS or origin and urlsplit(origin).netloc != request.headers["host"]:
        raise refuse(403, t("Choose a password in Settings, Access, or add this name to TISSERIN_ALLOWED_HOSTS."))


def check_user(request: Request, response: Response) -> None:
    if access.is_new():
        raise refuse(401, t("Choose a password first."))
    if not access.is_closed():
        return check_local(request)
    cookie = request.cookies.get(COOKIE, "")
    if config.TOKEN and access.same(request.headers.get("authorization", ""), f"Bearer {config.TOKEN}") or access.is_open(cookie):
        return
    if not (config.OIDC_ISSUER and sso.is_open(cookie)):
        raise refuse(401, t("Sign in in another tab, then try again."))
    if again := sso.renewed(cookie):
        remember(request, response, again)


def check_tool(request: Request) -> None:
    """Applications and tools: their own token, in a header or, for those that cannot, in the address."""
    given = request.headers.get("authorization", "").removeprefix("Bearer ") or request.query_params.get("token", "")
    if access.is_tool(given):
        return
    if given or config.WEBHOOK_TOKEN or access.is_closed() or access.is_new():
        raise refuse(401, "wrong token" if given else "a token is needed: Settings, Access")
    check_local(request)


def who(request: Request) -> str:
    """The person, for the history: known when they signed in with their account."""
    cookie = request.cookies.get(COOKIE, "")
    entry = sso.entry_of(cookie.partition(".")[0]) if config.OIDC_ISSUER and sso.is_open(cookie) else ""
    return "" if entry == "*" else entry


Who = Annotated[str, Depends(who)]


async def content_of(request: Request) -> object:
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BYTES:
            raise refuse(413, "over 900 kB")
    text = raw.decode("utf-8", "replace")
    try:
        return json.loads(text)
    except ValueError:
        if "json" in request.headers.get("content-type", ""):
            raise refuse(400, "invalid JSON")
        return text


app = FastAPI(title="Tisserin", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def protect(request: Request, call_next):
    """No other site may show the editor in a frame, and the editor loads nothing from elsewhere."""
    answer = await call_next(request)
    answer.headers["content-security-policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    answer.headers["x-content-type-options"] = "nosniff"
    answer.headers["referrer-policy"] = "same-origin"
    if not request.url.path.startswith("/api/"):
        answer.headers["cache-control"] = "no-cache"
    return answer


private = APIRouter(prefix="/api", dependencies=[Depends(check_user)])
hooks = APIRouter(prefix="/api", dependencies=[Depends(check_tool)])


class NewWorkflow(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class Place(BaseModel):
    """Where the editor draws a node. No effect on a run."""
    x: float = Field(0, allow_inf_nan=False)
    y: float = Field(0, allow_inf_nan=False)
    collapsed: bool = False
    width: float | None = Field(None, gt=0, le=5000)  # those of a note
    height: float | None = Field(None, gt=0, le=5000)


class Created(NewWorkflow):
    """With a graph: a workflow exported here or elsewhere."""
    graph: Graph = Graph(nodes=[], edges=[])
    layout: dict[str, Place] = {}


class Workflow(NewWorkflow):
    version: int
    enabled: bool
    graph: Graph
    layout: dict[str, Place] | None = None  # absent: the current one is kept


class Group(NewWorkflow):
    """Nodes to use again."""
    version: int = 0
    graph: Graph
    layout: dict[str, Place] = {}


class Start(BaseModel):
    node: str
    output: str = ""  # for an alert: firing or resolved


class Retry(BaseModel):
    node: str


class Login(BaseModel):
    token: str = Field(max_length=1000)  # or the password


def find(conn, workflow_id: int, lock: str = "") -> dict:
    workflow = conn.execute(f"SELECT * FROM workflows WHERE id = %s AND deleted_at IS NULL {lock}", (workflow_id,)).fetchone()
    if not workflow:
        raise refuse(404, t("This workflow no longer exists."))
    workflow["triggers"] = conn.execute(
        "SELECT node_id, type, value, next_at FROM triggers WHERE workflow_id = %s", (workflow_id,)).fetchall()
    return workflow


def drawn(workflow: dict) -> dict:
    """For the editor: what it draws, instead of what runs."""
    drawing = workflow.pop("drawing")
    return {**workflow, "graph": drawing or workflow["graph"]}


def places(layout: dict[str, Place], graph: Graph) -> dict:
    ids = {n.id for n in graph.nodes}
    return {i: p.model_dump(exclude_none=True) for i, p in layout.items() if i in ids}


def put_together(conn, graph: Graph, workflow_id: int | None = None) -> tuple[Graph, dict | None]:
    try:
        runs, drawing = groups.put_together(conn, graph)
        calls.check(conn, workflow_id, runs)
        return runs, drawing
    except ValueError as error:
        raise refuse(400, str(error))


def ready(conn, workflow_id: int, graph: Graph, wanted: bool, known: set = frozenset(), was_called: bool = False) -> bool:
    """Is it on, once saved? One that others call has no switch: it is, as soon as it is complete."""
    called = calls.is_called(graph)
    errors = activation_errors(graph, known) + calls.errors(conn, graph) if wanted or called else []
    if called or was_called:
        try:
            calls.follow(conn, workflow_id, graph, called and not errors)
        except calls.Refused as error:
            raise refuse(422, str(error), for_editor(errors))
        if called:
            return not errors
    if errors:
        raise refuse(422, t("This workflow cannot run yet."), for_editor(errors))
    return wanted


def for_editor(errors: list[dict]) -> list[dict]:
    """What is wrong inside a linked group is said on it."""
    return list({(e["node"] and outer(e["node"]), e["text"]): {**e, "node": e["node"] and outer(e["node"])} for e in errors}.values())


@app.get("/healthz")
def healthz():
    db.query("SELECT 1")
    return {"ok": True}


@app.get("/metrics", response_class=PlainTextResponse)
def metrics():
    lines = ["# TYPE tisserin_runs gauge"]
    lines += [f'tisserin_runs{{status="{r["status"]}"}} {r["n"]}' for r in db.query("SELECT status, count(*) n FROM runs GROUP BY 1 ORDER BY 1")]
    lines.append("# TYPE tisserin_signals gauge")
    lines += [f'tisserin_signals{{signal="{r["name"]}",routed="{str(r["routed"]).lower()}"}} {r["n"]}' for r in db.query(
        "SELECT name, workflows > 0 AS routed, count(*) n FROM signals GROUP BY 1, 2 ORDER BY 1, 2")]
    # To know when to add engines or workers.
    [n] = db.query("""SELECT (SELECT count(*) FROM inbox) AS inbox, (SELECT count(*) FROM tasks WHERE worker IS NULL) AS waiting,
                             (SELECT count(*) FROM tasks WHERE worker IS NOT NULL) AS working""")
    lines += ["# TYPE tisserin_inbox gauge", f"tisserin_inbox {n['inbox']}", "# TYPE tisserin_tasks gauge",
              f'tisserin_tasks{{status="waiting"}} {n["waiting"]}', f'tisserin_tasks{{status="working"}} {n["working"]}']
    lines.append("# TYPE tisserin_processes gauge")
    lines += [f'tisserin_processes{{role="{r["role"]}"}} {r["n"]}' for r in db.query(
        f"SELECT role, count(*) n FROM processes WHERE beat_at > now() - interval '{queues.ALIVE}' GROUP BY 1 ORDER BY 1")]
    return "\n".join(lines) + "\n"


# --- applications and tools ----------------------------------------------------------

@hooks.post("/signals/{name}", status_code=202)
async def receive_signal(name: str, request: Request):
    """Any JSON. Sent again with the same delivery id, it starts nothing."""
    if name not in config.SIGNALS:
        raise refuse(404, f"unknown signal: set TISSERIN_SIGNAL_{name.upper().replace('.', '_').replace('-', '_')}")
    event = request.headers.get("idempotency-key") or request.headers.get("x-github-delivery") or ""
    await run_in_threadpool(triggers.message, name, await content_of(request), event)
    return {}


@hooks.post("/alerts", status_code=202)
async def receive_alerts(request: Request):
    """The webhook of a Grafana contact point, or of Alertmanager."""
    try:
        signals = monitoring.received(await content_of(request))
    except (KeyError, TypeError, AttributeError) as error:
        raise refuse(400, f"not a Grafana notification: {error!r}")
    await run_in_threadpool(triggers.alerts, signals)
    return {}


@hooks.post("/finished", status_code=202)
async def receive_finished(request: Request):
    """The end of an agent or an action that answers later."""
    content = await content_of(request)
    if not isinstance(content, dict) or not (content.get("id") or content.get("agent")):
        raise refuse(400, "expected {id, status, result, error, url}")
    await run_in_threadpool(triggers.finished, content)
    return {}


# --- editor --------------------------------------------------------------------------

@app.get("/api/language")
def language():
    """Open: the sign-in page needs it."""
    return {"lang": LANG, "messages": MESSAGES, "sso": bool(config.OIDC_ISSUER), "token": bool(config.TOKEN or config.PASSWORD), "password": bool(config.PASSWORD), "setup": access.is_new()}


@app.post("/api/login", status_code=204)
def login(body: Login, request: Request, response: Response):
    if not (session := access.opens(body.token)):
        raise refuse(401, t("Wrong password.") if config.PASSWORD else t("Wrong token."))
    remember(request, response, session)


class Setup(BaseModel):
    code: str = Field(max_length=100)
    password: str = Field(max_length=200)


@app.post("/api/setup", status_code=204)
def set_up(body: Setup, request: Request, response: Response):
    """The first visit of a new installation."""
    if not access.is_new():
        raise refuse(409, t("A password is already chosen."))
    attempt(access.set_up, body.code, body.password)
    remember(request, response, access.session(config.PASSWORD))


def is_https(request: Request) -> bool:
    return request.headers.get("x-forwarded-proto", request.url.scheme) == "https"


def remember(request: Request, response: Response, session: str) -> None:
    response.set_cookie(COOKIE, session, max_age=sso.SECONDS, httponly=True, samesite="strict", secure=is_https(request))


@app.get("/api/login/start")
def start_sign_in(request: Request):
    if not config.OIDC_ISSUER:
        raise refuse(404, "not found")
    try:
        address, kept = sso.begin()
    except sso.ERRORS as error:
        log.warning("sign-in: %s does not answer: %r", config.OIDC_ISSUER, error)
        return RedirectResponse("/#unreachable", 303)
    answer = RedirectResponse(address, 303)
    answer.set_cookie(SIGNING_IN, kept, max_age=600, path="/api/login", httponly=True, samesite="lax", secure=is_https(request))
    return answer


@app.get("/api/login/callback")
def finish_sign_in(request: Request, code: str = "", state: str = "", error: str = ""):
    if not config.OIDC_ISSUER:
        raise refuse(404, "not found")
    try:
        user = sso.finish(code, state, request.cookies.get(SIGNING_IN, ""))
        entry = sso.allowed(user)
        if not entry:
            log.warning("sign-in: %r (email %r, verified: %r) is not in TISSERIN_OIDC_USERS",
                        user.get("preferred_username"), user.get("email"), user.get("email_verified"))
    except sso.ERRORS as problem:
        log.warning("sign-in refused: %r", error or problem)
        entry = ""
    answer = RedirectResponse("/" if entry else "/#refused", 303)
    if entry:
        remember(request, answer, sso.session(entry))
    answer.delete_cookie(SIGNING_IN, path="/api/login")
    return answer


@private.get("/config")
def read_config():
    """What this installation offers: the editor only shows nodes that can work."""
    def described(name: str, fields: list[str]) -> dict:
        app_name, _, rest = name.partition(".")
        return {"name": name, "app": app_name, "appLabel": config.title(app_name), "label": config.title(rest, name), "fields": fields}

    def offered(name: str, target: config.Target) -> dict:
        found = described(name, list(config.settings(name))) | {"defaults": config.settings(name), "datetimes": target.datetimes}
        if target.form is None:
            return found
        return found | {"label": target.title, "icon": target.icon, "passes": target.passes, "form": [
            {"name": key, "label": s.label, "type": s.type, "choices": list(s.choices.items()), "default": s.default, "firstLine": s.first_line} for key, s in target.form.items()]}
    return {"timezone": config.ZONE.key, "address": config.PUBLIC_URL, "agents": [{"slug": slug, "name": config.title(slug)} for slug in config.AGENTS],
            "signals": [{"name": name, "app": name.partition(".")[0], "topic": config.KAFKA_SIGNALS + name if config.KAFKA else "", "fields": [f for f in signal.fields if f not in ("id", "text")]} for name, signal in sorted(config.SIGNALS.items())],
            "actions": [offered(name, target) for name, target in sorted(config.ACTIONS.items())], "pluginProblems": config.PLUGIN_PROBLEMS,
            "calendars": [{"slug": slug, "name": config.title(slug)} for slug in config.CALENDARS],
            "databases": [{"slug": slug, "name": config.title(slug), "write": base.write} for slug, base in config.DATABASES.items()], "alerts": bool(config.GRAFANA), "logs": bool(config.LOKI), "metrics": bool(config.PROMETHEUS), "kafka": bool(config.KAFKA), "logLabel": config.LOKI_LABEL}


@private.get("/workflows")
def list_workflows():
    return db.query("""
        SELECT w.id, w.name, w.enabled, w.updated_at,
               (SELECT min(next_at) FROM triggers t WHERE t.workflow_id = w.id) AS next_at,
               (SELECT status FROM runs r WHERE r.workflow_id = w.id ORDER BY created_at DESC LIMIT 1) AS last_status
        FROM workflows w WHERE w.deleted_at IS NULL ORDER BY lower(w.name), w.id""")


@private.get("/home")
def read_home():
    """The first page. Without a database, only that it does not answer."""
    try:
        with db.pool.connection(timeout=4) as conn:
            began = time.monotonic()
            conn.execute("SELECT 1")
            spent = max(1, round((time.monotonic() - began) * 1000))
            return {"health": {"database": spent, **queues.health(conn)}, **overview(conn)}
    except OperationalError as error:
        log.warning("database: %s", error)
        return {"health": {"database": None, "engines": 0, "workers": 0, "places": 0, "busy": 0, "waiting": 0, "inbox": 0}}


def overview(conn) -> dict:
    kept = "JOIN workflows w ON w.id = r.workflow_id AND w.deleted_at IS NULL"
    workflows = conn.execute("""
        SELECT w.id, w.name, w.enabled, (SELECT min(next_at) FROM triggers t WHERE t.workflow_id = w.id AND next_at > now()) AS next_at,
               (SELECT coalesce(jsonb_agg(jsonb_build_object('type', n->>'type', 'value', coalesce(n->>'value', ''))), '[]') FROM jsonb_array_elements(w.graph->'nodes') n
                WHERE n->>'type' = ANY(%s) AND NOT coalesce((n->>'off')::boolean, false)) AS starts,
               ARRAY(SELECT status FROM (SELECT status, created_at FROM runs r WHERE r.workflow_id = w.id ORDER BY created_at DESC LIMIT 14) x ORDER BY created_at) AS runs,
               (SELECT max(created_at) FROM runs r WHERE r.workflow_id = w.id) AS last_at
        FROM workflows w WHERE w.deleted_at IS NULL ORDER BY last_at DESC NULLS LAST, lower(w.name), w.id""", (["signal", "alert", "kafka", "dbrows", "event", "failure", "button", "in", *TIMES],)).fetchall()
    used = {row["id"]: row["workflows"] for row in calls.everything(conn)}
    coming = conn.execute("""SELECT DISTINCT t.workflow_id, w.name, t.next_at FROM triggers t JOIN workflows w ON w.id = t.workflow_id
                             WHERE w.deleted_at IS NULL AND w.enabled AND t.next_at > now() ORDER BY t.next_at, w.name LIMIT 5""").fetchall()
    last = conn.execute(f"SELECT r.id, r.workflow_id, w.name, r.status, r.created_at FROM runs r {kept} ORDER BY r.created_at DESC LIMIT 5").fetchall()
    # A workflow whose last run failed: gone as soon as it works again, or after a week.
    failed = conn.execute(f"""
        SELECT r.id, r.workflow_id, w.name, r.created_at,
               coalesce((SELECT left(error, 300) FROM steps s WHERE s.run_id = r.id AND status = 'failed' ORDER BY finished_at LIMIT 1), '') AS error,
               ARRAY(SELECT DISTINCT s.node_id FROM steps s JOIN LATERAL jsonb_array_elements(r.graph->'nodes') n ON n->>'id' = s.node_id
                     WHERE s.run_id = r.id AND s.status = 'failed' AND n->>'type' = ANY(%s)) AS nodes
        FROM (SELECT DISTINCT ON (workflow_id) * FROM runs WHERE created_at > now() - interval '7 days' ORDER BY workflow_id, created_at DESC) r {kept}
        WHERE r.status = 'failed' ORDER BY r.created_at DESC LIMIT 5""", (["agent", "action", "http", "dbwrite", "call", *READ],)).fetchall()
    return {"groups": [{"id": g["id"], "name": g["name"], "workflows": g["workflows"]} for g in groups.everything(conn)], "workflows": [{**w, "callers": used.get(w["id"])} for w in workflows], "coming": coming, "last": last, "failed": failed}


@private.post("/workflows", status_code=201)
def create_workflow(new: Created):
    """Disabled, unless others are to call it: an imported workflow may name tools that do not exist here."""
    with db.pool.connection() as conn:
        graph, drawing = put_together(conn, new.graph)
        created = conn.execute("INSERT INTO workflows (name, graph, drawing, layout) VALUES (%s, %s, %s, %s) RETURNING id",
                               (new.name, Jsonb(graph.stored()), drawing and Jsonb(drawing), Jsonb(places(new.layout, new.graph)))).fetchone()
        if calls.is_called(graph) and ready(conn, created["id"], graph, False):
            conn.execute("UPDATE workflows SET enabled = true WHERE id = %s", (created["id"],))
        return drawn(find(conn, created["id"]))


@private.get("/workflows/{workflow_id}")
def get_workflow(workflow_id: int):
    with db.pool.connection() as conn:
        return drawn(find(conn, workflow_id))


@private.put("/workflows/{workflow_id}")
def save_workflow(workflow_id: int, new: Workflow):
    """A draft may be incomplete; an enabled workflow must be able to run."""
    with db.pool.connection() as conn:
        graph, drawing = put_together(conn, new.graph, workflow_id)
        old = find(conn, workflow_id, "FOR UPDATE")
        if old["version"] != new.version:
            raise refuse(409, t("This workflow was saved elsewhere since you opened it."))
        known = {(row["node_id"], row["value"]) for row in old["triggers"]}
        enabled = ready(conn, workflow_id, graph, new.enabled, known, any(n["type"] == "in" for n in old["graph"]["nodes"]))
        layout = places({i: Place(**p) for i, p in old["layout"].items()} if new.layout is None else new.layout, new.graph)
        conn.execute("""UPDATE workflows SET name = %s, graph = %s, drawing = %s, layout = %s, enabled = %s, failing = failing AND %s, version = version + 1,
                        updated_at = now() WHERE id = %s""", (new.name, Jsonb(graph.stored()), drawing and Jsonb(drawing), Jsonb(layout), enabled, enabled, workflow_id))
        triggers.sync(conn, workflow_id, graph, enabled)
        return drawn(find(conn, workflow_id))


@private.get("/calls")
def list_calls():
    """The workflows that others can call, with their sockets."""
    with db.pool.connection() as conn:
        return calls.everything(conn)


@private.get("/groups")
def list_groups():
    with db.pool.connection() as conn:
        return groups.everything(conn)


@private.post("/groups", status_code=201)
def create_group(new: Group):
    with db.pool.connection() as conn:
        try:
            return {"id": groups.create(conn, new.name, new.graph, places(new.layout, new.graph))}
        except groups.Refused as error:
            raise refuse(422, str(error))


@private.put("/groups/{group_id}", status_code=204)
def save_group(group_id: int, new: Group):
    """For all the workflows that link it."""
    with db.pool.connection() as conn:
        old = conn.execute("SELECT version FROM groups WHERE id = %s FOR UPDATE", (group_id,)).fetchone()
        if not old:
            raise refuse(404, t("This group no longer exists."))
        if old["version"] != new.version:
            raise refuse(409, t("This group was saved elsewhere since you opened it."))
        try:
            groups.save(conn, group_id, new.name, new.graph, places(new.layout, new.graph))
        except groups.Refused as error:
            raise refuse(422, str(error))


@private.delete("/groups/{group_id}", status_code=204)
def delete_group(group_id: int):
    with db.pool.connection() as conn:
        try:
            groups.remove(conn, group_id)
        except groups.Refused as error:
            raise refuse(409, str(error))


SharedName = Annotated[str, Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,59}$")]


def change_shared(kind: str, name: str, new: shared.Shared, keep: bool, author: str = "") -> list[dict]:
    if problem := shared.error(kind, new.content):
        raise refuse(422, problem)
    with db.pool.connection() as conn:
        try:
            return shared.change(conn, kind, name, new, keep, author)
        except shared.Unknown:
            raise refuse(409, t("Saved elsewhere since you opened it.") if new.version else t("This name is taken."))


def share(kind: str) -> None:
    """The addresses of what workflows share: /schemas and /prompts."""

    @private.get(f"/{kind}s")
    def list_shared():
        with db.pool.connection() as conn:
            return shared.everything(conn, kind)

    @private.post(f"/{kind}s/{{name}}/check")
    def check_shared(name: SharedName, new: shared.Shared):
        """What saving it would do to the workflows that use it."""
        return change_shared(kind, name, new, False)

    @private.put(f"/{kind}s/{{name}}")
    def save_shared(name: SharedName, new: shared.Shared, author: Who):
        """Saves it for all the workflows that use it, and says what changed in each."""
        return change_shared(kind, name, new, True, author)

    @private.delete(f"/{kind}s/{{name}}", status_code=204)
    def delete_shared(name: SharedName, author: Who):
        with db.pool.connection() as conn:
            try:
                shared.remove(conn, kind, name, author)
            except ValueError as error:
                raise refuse(409, str(error))


for shared_kind in shared.KINDS:
    share(shared_kind)


# --- settings ------------------------------------------------------------------------

class Header(BaseModel):
    name: str = Field("", max_length=100)
    value: str | None = Field(None, max_length=5000)  # absent: the one it has


class Tool(BaseModel):
    """An agent, an action, a signal, a calendar or a database."""
    name: str = Field("", max_length=80)
    by: Literal["http", "kafka"] = "http"
    url: str = Field("", max_length=5000)
    headers: list[Header] = Field([], max_length=20)
    topic: str = Field("", max_length=250)
    fields: str = Field("", max_length=5000)
    type: str = Field("", max_length=20)  # of a database, and what follows
    address: str = Field("", max_length=300)
    database: str = Field("", max_length=200)
    user: str = Field("", max_length=200)
    password: str | None = Field(None, max_length=1000)  # absent: the one it has
    write: bool = False
    new: bool = False


Kind = Literal["agents", "actions", "signals", "calendars", "databases"]
Slug = Annotated[str, Path(max_length=125)]
Values = dict[str, str | None]


USES = {"agent": "agents", "action": "actions", "signal": "signals", "alert": "signals", "event": "calendars", "dbrows": "databases", "dbread": "databases", "dbwrite": "databases"}


def workflows_using() -> dict[tuple[str, str], list[str]]:
    """{(kind, slug): names of the workflows}"""
    found: dict[tuple[str, str], list[str]] = {}
    for row in db.query("SELECT name, graph FROM workflows WHERE deleted_at IS NULL UNION ALL SELECT name, graph FROM groups ORDER BY name"):
        slugs = {(USES[n["type"]], config.ALERT if n["type"] == "alert" else n.get("value", "").partition("/")[0]) for n in row["graph"]["nodes"] if n["type"] in USES}
        for key in slugs:
            found.setdefault(key, []).append(row["name"])
    return found


def attempt(call, *args):
    try:
        return call(*args)
    except settings.Refused as error:
        raise refuse(422, str(error))


def check_editable() -> None:
    if not settings.CIPHER:
        raise refuse(409, t("Set TISSERIN_KEY to change the settings here."))


def keep(changes: dict[str, str | None], author: str) -> None:
    zone = config.ZONE.key
    attempt(settings.save, changes, author)
    if config.ZONE.key != zone:
        with db.pool.connection() as conn:
            triggers.retime(conn)


@private.get("/settings")
def read_settings():
    """All of them, without the secrets: only whether they are set."""
    values, uses = settings.everything(), workflows_using()

    def tools(kind: str) -> list[dict]:
        found = [{"slug": slug, "name": config.title(slug.rpartition(".")[2], slug), "used": uses.get((kind, slug), []),
                  **({"by": "signal", "fields": value} if kind == "signals" else settings.cut_database(value) if kind == "databases" else settings.cut(value))} for slug, (_, value) in settings.declared(kind, values).items()]
        if kind == "actions":
            found += [{"slug": slug, "name": target.title or config.title(slug.rpartition(".")[2], slug), "used": uses.get((kind, slug), []), "by": "plugin" if slug in config.PLUGINS else "built-in"}
                      for slug, target in config.ACTIONS.items() if slug not in {f["slug"] for f in found}]
        return sorted(found, key=lambda f: f["name"].lower())
    services = {name: {"values": {key: values.get(key, "").strip() for key in (address, *others)}, "secret": secret, "hasSecret": bool(values.get(secret, "").strip())}
                for name, (address, others, secret) in settings.SERVICES.items()}
    return {"editable": bool(settings.CIPHER), "access": access.shown(), **{kind: tools(kind) for kind in settings.TOOLS}, "services": services,
            "general": {name: values.get(name, "").strip() or default for name, default in settings.GENERAL.items()} | {"TISSERIN_TIMEZONE": config.ZONE.key, "TISSERIN_DATA_LANG": config.DATA_LANG},
            "languages": ["en", *sorted(f.stem for f in (File(__file__).parent / "locales").glob("*.json"))],
            "deployment": {"version": __version__, "address": config.PUBLIC_URL, "accounts": config.OIDC_ISSUER, "users": sorted(config.OIDC_USERS), "token": bool(config.TOKEN), "webhookToken": bool(config.WEBHOOK_TOKEN),
                           "plugins": sorted(config.PLUGINS), "answers": sorted(config.ANSWERS)}}


@private.put("/settings", status_code=204)
def save_values(values: Values, author: Who):
    """The settings of a service, or the general ones."""
    check_editable()
    keep(attempt(settings.values_of, values), author)


@private.post("/settings/services/{name}/test", status_code=204)
def try_service(name: Literal["grafana", "loki", "prometheus", "kafka", "email"], values: Values):
    changes = attempt(settings.values_of, values)
    probe(probes.service, name, attempt(settings.build, {**settings.everything(), **changes}))


def probe(call, *args) -> None:
    try:
        call(*args)
    except (*monitoring.ERRORS, OSError) as error:
        raise refuse(502, str(error) or type(error).__name__)


@private.put("/settings/{kind}/{slug}", status_code=204)
def save_tool(kind: Kind, slug: Slug, tool: Tool, author: Who):
    check_editable()
    keep(attempt(settings.tool, kind, slug, tool.model_dump(), tool.new), author)


@private.post("/settings/{kind}/{slug}/test", status_code=204)
def try_tool(kind: Literal["agents", "actions", "calendars", "databases"], slug: Slug, tool: Tool):
    changes = attempt(settings.tool, kind, slug, tool.model_dump(), tool.new)
    probe(probes.target, kind, slug, attempt(settings.build, {**settings.everything(), **changes}))


@private.delete("/settings/{kind}/{slug}", status_code=204)
def delete_tool(kind: Kind, slug: Slug, author: Who):
    check_editable()
    if names := workflows_using().get((kind, slug)):
        raise refuse(409, t("Used by {names}.", names=", ".join(names)))
    keep(attempt(settings.tool, kind, slug, None), author)


# --- access ------------------------------------------------------------------------------

class Password(BaseModel):
    password: str = Field(max_length=200)


class Accounts(BaseModel):
    issuer: str = Field(max_length=500)
    client: str = Field(max_length=300)
    secret: str | None = Field(None, max_length=1000)  # absent: the one it has
    users: str = Field(max_length=5000)


class Address(BaseModel):
    address: str = Field(max_length=500)


class TokenName(BaseModel):
    name: str = Field(max_length=80)


class Secret(BaseModel):
    name: str = Field(max_length=80)
    url: str = Field(max_length=2000)
    header: str = Field("Authorization", max_length=100)
    value: str | None = Field(None, max_length=5000)  # absent: the one it has
    new: bool = False


@private.put("/access/password", status_code=204)
def change_password(body: Password, request: Request, response: Response, author: Who):
    check_editable()
    attempt(access.choose, body.password, author)
    if not (config.OIDC_ISSUER and sso.is_open(request.cookies.get(COOKIE, ""))):
        remember(request, response, access.session(config.PASSWORD))


@private.put("/access/accounts", status_code=204)
def save_accounts(body: Accounts, author: Who):
    """Tried first: what does not answer is not saved."""
    check_editable()
    changes = attempt(access.accounts, body.model_dump())
    probe(access.try_accounts, changes)
    keep(changes, author)


@private.post("/access/accounts/test", status_code=204)
def try_accounts(body: Accounts):
    probe(access.try_accounts, attempt(access.accounts, body.model_dump()))


@private.delete("/access/accounts", status_code=204)
def remove_accounts(author: Who):
    check_editable()
    keep(attempt(access.no_accounts), author)


@private.put("/access/address", status_code=204)
def save_address(body: Address, author: Who):
    check_editable()
    keep(attempt(access.address, body.address), author)


@private.post("/access/tokens", status_code=201)
def add_token(body: TokenName, author: Who):
    return {"token": attempt(access.new_token, body.name, author)}


@private.delete("/access/tokens/{token_id}", status_code=204)
def revoke_token(token_id: int, author: Who):
    if not access.revoke(token_id, author):
        raise refuse(404, "not found")


@private.post("/access/secrets/test", status_code=204)
def try_secret(body: Address):
    """The secret is not sent: its server only has to answer."""
    if not access.is_address(body.address.strip()):
        raise refuse(422, t("Expected an address: https://…"))
    probe(probes.server, body.address.strip())


@private.put("/access/secrets/{slug}", status_code=204)
def save_secret(slug: Slug, body: Secret, author: Who):
    attempt(access.save_secret, slug, body.model_dump(), author)


@private.delete("/access/secrets/{slug}", status_code=204)
def remove_secret(slug: Slug, author: Who):
    if not access.remove_secret(slug, author):
        raise refuse(404, "not found")


@private.get("/changes")
def list_changes():
    """The last ones, without what they hold. current: what is in use now."""
    rows = db.query("""SELECT id, kind, name, author, created_at, content IS NULL AS removed, id = max(id) OVER (PARTITION BY kind, name) AS current,
                              kind IN ('token', 'secret') OR name = %s AS fixed
                       FROM changes ORDER BY id DESC LIMIT 200""", settings.PASSWORD)
    return [{**row, "about": about, "name": name} for row in rows for about, name in [settings.label(row["kind"], row["name"])]]


@private.get("/changes/{change_id}/content")
def read_change(change_id: int):
    """A schema or a prompt as it was, to look at it before saving it again."""
    found = db.one("SELECT name, content FROM changes WHERE id = %s AND kind = ANY(%s) AND content IS NOT NULL", change_id, list(shared.KINDS))
    if not found:
        raise refuse(404, "not found")
    return found


@private.post("/changes/{change_id}/restore", status_code=204)
def restore_setting(change_id: int, author: Who):
    check_editable()
    try:
        with db.pool.connection() as conn:
            changes = settings.as_it_was(conn, change_id)
    except LookupError:
        raise refuse(404, "not found")
    keep(changes, author)


def cancel(conn, where: str, value: object) -> None:
    """With the runs they called; and the step that called one of them is told."""
    stopped = [run["id"] for run in conn.execute(f"""UPDATE runs SET status = 'cancelled', finished_at = now()
                                                     WHERE {where} = %s AND status = 'running' RETURNING id::text""", (value,)).fetchall()]
    queues.cancel(conn, stopped)
    for run_id in stopped:
        calls.returned(conn, run_id)
        cancel(conn, "split_part(caller, ':', 1)", run_id)


@private.delete("/workflows/{workflow_id}", status_code=204)
def delete_workflow(workflow_id: int):
    """The history stays in the database; runs in progress stop here."""
    with db.pool.connection() as conn:
        conn.execute(shared.LOCK)
        find(conn, workflow_id, "FOR UPDATE")
        if used := calls.callers(conn, workflow_id):
            raise refuse(409, t("Used by {names}.", names=", ".join(w["name"] for w in used)))
        conn.execute("UPDATE workflows SET deleted_at = now(), enabled = false WHERE id = %s", (workflow_id,))
        conn.execute("DELETE FROM triggers WHERE workflow_id = %s", (workflow_id,))
        conn.execute("DELETE FROM held WHERE workflow_id = %s", (workflow_id,))
        conn.execute("DELETE FROM watches WHERE workflow_id = %s", (workflow_id,))
        cancel(conn, "workflow_id", workflow_id)


@private.post("/workflows/{workflow_id}/runs", status_code=201)
def start(workflow_id: int, body: Start):
    """Runs now from a start, even when the workflow is disabled. A signal replays the last one received."""
    with db.pool.connection() as conn:
        workflow = find(conn, workflow_id)
        graph = Graph.model_validate(workflow["graph"])
        node = next((n for n in graph.nodes if n.id == body.node), None)
        if not node or body.output not in node.outputs or not (
                node.type in ("signal", "kafka", "dbrows", "button", "in", *OUTPUTS, *TIMES) or graph.static(node)):
            raise refuse(400, t("Only a signal, a time, or data nothing starts can be run."))
        path = graph.reachable(node.id, body.output)
        needed = path | {e.source for e in graph.edges if e.target in path and graph.static(graph.node(e.source))}
        errors = [{"node": n.id, "text": text} for n in graph.nodes if n.id in needed and not n.off and (text := value_error(n))]
        if not any(graph.node(i).type in ENDS or graph.holds(i) for i in path):
            errors.append({"node": node.id, "text": t("Leads to no agent, action or preview.")})
        if node.off:
            errors.append({"node": node.id, "text": t("This node is off.")})
        replayed = node.type in ("signal", "kafka", "dbrows", *OUTPUTS)
        signal = None if not replayed or errors else calendars.sample(conn, node) if node.type == "event" else failures.sample(conn, node, body.output) if node.type == "failure" else ask(config.title(node.value) if node.type == "dbrows" else "Kafka", last_signal, node, body.output)
        if replayed and not signal and not errors:
            errors.append({"node": node.id, "text": t("No such event in the calendar.") if node.type == "event" else t("No message in this topic.") if node.type == "kafka" else t("No row in this table.") if node.type == "dbrows" else t("No run to replay.") if node.type == "failure" else t("Nothing received in 30 days: nothing to replay.")})
        if errors:
            raise refuse(422, t("Cannot run from this node."), for_editor(errors))
        return {"id": triggers.start(conn, workflow_id, workflow["graph"], node.id, body.output, signal, variables([signal]) if signal else {})}


@private.get("/workflows/{workflow_id}/runs")
def list_runs(workflow_id: int):
    runs = db.query("""SELECT id::text, source, status, created_at, finished_at FROM runs
                       WHERE workflow_id = %s ORDER BY created_at DESC LIMIT %s""", workflow_id, config.RUNS_SHOWN)
    # A long loop has thousands of steps: the last ones of each node, by status, and how many there are.
    steps = db.query("""SELECT s.run_id::text, s.key, s.node_id, s.error, s.retrying, s.url, s.count, s.status, n.node->>'type' AS type,
                               coalesce(n.node->>'value', '') AS value, coalesce((n.node->>'off')::boolean, false) AS off
                        FROM (SELECT *, count(*) OVER same AS count, row_number() OVER (same ORDER BY created_at DESC, key DESC) AS place
                              FROM (SELECT t.run_id, t.key, t.node_id, t.error, t.url, t.created_at, coalesce(k.problem, '') AS retrying,
                                           CASE WHEN k.id IS NULL OR k.worker IS NOT NULL THEN t.status ELSE 'queued' END AS status
                                    FROM steps t LEFT JOIN tasks k ON k.id = t.run_id || ':' || t.key
                                    WHERE t.run_id = ANY(%s::uuid[])) seen
                              WINDOW same AS (PARTITION BY run_id, node_id, status)) s
                        JOIN runs r ON r.id = s.run_id
                        JOIN LATERAL jsonb_array_elements(r.graph->'nodes') n(node) ON n.node->>'id' = s.node_id
                        WHERE s.place <= %s AND n.node->>'type' IN ('agent', 'action', 'http', 'logs', 'metric', 'dbread', 'dbwrite', 'dbrows', 'union', 'group', 'foreach', 'collect', 'if', 'math', 'bool', 'keyvalue', 'tojson', 'preview', 'call', 'out', 'split', 'strip', 'replace', 'contains', 'length', 'count')
                        ORDER BY s.created_at, s.key""", [r["id"] for r in runs], STEPS_SHOWN)
    # How many times each output was taken, for the counts on the cables.
    passed = db.query("""SELECT s.run_id::text, s.node_id, CASE WHEN s.node_id = r.source THEN r.output ELSE s.branch END AS output, count(*) AS n
                         FROM steps s JOIN runs r ON r.id = s.run_id
                         WHERE s.run_id = ANY(%s::uuid[]) AND s.status = 'done' AND s.branch <> %s GROUP BY 1, 2, 3""", [r["id"] for r in runs], NOW)
    for run in runs:
        run["passed"] = {f"{p['node_id']}:{p['output']}": p["n"] for p in passed if p["run_id"] == run["id"]}
        run["steps"] = [s for s in steps if s["run_id"] == run["id"]]
    return runs


@private.get("/runs/{run_id}/steps/{key}")
def read_step(run_id: UUID, key: str):
    """What a step received and answered."""
    step = db.one("""SELECT s.input, s.output, coalesce(nullif(k.problem, ''), s.error) AS error, s.url
                     FROM steps s LEFT JOIN tasks k ON k.id = s.run_id || ':' || s.key WHERE s.run_id = %s AND s.key = %s""", run_id, key)
    if not step:
        raise refuse(404, "not found")
    return step


@private.post("/runs/{run_id}/cancel", status_code=204)
def cancel_run(run_id: UUID):
    """Nothing else leaves, and commands are stopped. A tool that answers later goes on by itself."""
    with db.pool.connection() as conn:
        cancel(conn, "id", run_id)


@private.post("/runs/{run_id}/retry", status_code=202)
def retry_run(run_id: UUID, body: Retry):
    """Does again what failed at a node, in the same run: what succeeded is not touched."""
    with db.pool.connection() as conn:
        if body.node not in failures.to_retry(conn, str(run_id)):
            raise refuse(409, t("Nothing to retry here."))
        failures.ask_again(conn, str(run_id), body.node)


def last_signal(node: Node, output: str) -> dict | None:
    """The last signal received that would have started this node."""
    if node.type == "kafka":
        found = kafka.last_message(node.value)
        return found and triggers.understood(found["message"], node.params)
    if node.type == "dbrows":
        found = databases.last_row(config.DATABASES[node.value], node.params["table"], node.params["column"])
        return found and {"text": found}
    if node.type == "signal":
        found = db.one("SELECT content FROM signals WHERE name = %s ORDER BY received_at DESC LIMIT 1", node.value)
        return found and found["content"]
    rows = db.query("SELECT content FROM signals WHERE name = %s AND content->>'status' = %s ORDER BY received_at DESC LIMIT 1000", config.ALERT, output)
    return next((r["content"] for r in rows if node.awaits(r["content"])), None)


def ask(service: str, call, *args):
    try:
        return call(*args)
    except monitoring.ERRORS as error:
        raise refuse(502, t("{service} does not answer: {error}", service=service, error=error or type(error).__name__))


@private.get("/grafana")
def browse_alerts():
    return ask("Grafana", monitoring.rules)


@private.get("/events")
def browse_events():
    return calendars.browse()


@private.get("/logs")
def browse_logs():
    return ask("Loki", monitoring.sources)


@private.get("/metrics")
def browse_metrics():
    return ask("Prometheus", monitoring.metrics)


@private.get("/metrics/{name}")
def browse_metric(name: str = Path(pattern="^[a-zA-Z_:][a-zA-Z0-9_:]*$")):
    return ask("Prometheus", monitoring.metric_labels, name)


@private.get("/topics")
def browse_topics():
    check_kafka()
    return ask("Kafka", kafka.topics)


@private.get("/topics/{name}")
def browse_topic(name: str):
    """Its last message, to choose what to read in it; {} when it holds none."""
    check_kafka()
    return ask("Kafka", kafka.last_message, name) or {}


def database(slug: str) -> config.Database:
    if slug not in config.DATABASES:
        raise refuse(404, t("no longer configured"))
    return config.DATABASES[slug]


@private.get("/databases/{slug}/tables")
def browse_tables(slug: str):
    return ask(config.title(slug), databases.tables, database(slug))


class Trial(BaseModel):
    sql: str = Field(max_length=100_000)
    values: dict[str, str] = {}


@private.post("/databases/{slug}/try")
def try_sql(slug: str, trial: Trial):
    """What a query reads, to write it without running the workflow."""
    base = database(slug)
    if VARIABLE.search(" ".join([trial.sql, *trial.values.values()])):
        raise refuse(400, t("Replace the {{…}} with a value to test."))
    try:
        return {"text": databases.read(base, trial.sql, trial.values)[:5000]}
    except ValueError as error:
        raise refuse(400, str(error))


def check_kafka() -> None:
    if not config.KAFKA:
        raise refuse(404, "set KAFKA_BOOTSTRAP")


@private.get("/try")
def try_query(kind: Literal["logs", "metric"], query: str = Query(max_length=5000), minutes: int = Query(60, ge=1, le=10080), count: Literal["", "source"] = ""):
    """The beginning of what a query returns, to write it without running the workflow."""
    if VARIABLE.search(query):
        raise refuse(400, t("Replace the {{…}} with a value to test."))
    try:
        text = monitoring.metric(query) if kind == "metric" else monitoring.count_logs(query, minutes) if count else monitoring.logs(query, minutes, 20)
    except monitoring.ERRORS as error:
        raise refuse(400, str(error) or type(error).__name__)
    return {"text": text[:5000]}


@private.get("/cron")
def preview_cron(expression: str) -> datetime:
    try:
        return next_time("cron", expression)
    except ValueError:
        raise refuse(400, t("Invalid cron."))


app.include_router(private)
app.include_router(hooks)


@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE"], include_in_schema=False)
def unknown(path: str):
    raise refuse(404, "not found")


static = File(__file__).with_name("static")
if static.is_dir():
    app.mount("/", StaticFiles(directory=static, html=True))
