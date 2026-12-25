"""The calendars declared with TISSERIN_CALENDAR_<NAME>: read regularly, their events are kept here, so that a calendar that
does not answer delays nothing. A CalDAV calendar, or any address that gives an iCalendar file."""
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone

import recurring_ical_events
from icalendar import Calendar
from psycopg.types.json import Jsonb

from . import config, db, queues
from .config import ZONE
from .graph import CATEGORY, END, START, Node
from .i18n import said

log = logging.getLogger("tisserin.calendars")
PAST, AHEAD = timedelta(days=35), timedelta(days=400)
MOST = 5000  # occurrences kept for a calendar
CATCH_UP = timedelta(minutes=10)  # an event added a little late still starts


def moment(value: date | datetime) -> datetime:
    """A day starts at midnight, and a time without a zone is one, in the configured time zone."""
    if not isinstance(value, datetime):
        value = datetime(value.year, value.month, value.day)
    return value if value.tzinfo else value.replace(tzinfo=ZONE)


def described(name: str, event) -> dict:
    """What a workflow gets: the fields, and a text that says it all."""
    first, last = event.start, event.end
    is_day = not isinstance(first, datetime)
    if is_day:  # the standard excludes the last day
        shown = first.isoformat(), max(first, last - timedelta(days=1)).isoformat()
    else:
        shown = tuple(moment(at).astimezone(ZONE).isoformat(timespec="minutes") for at in (first, last))
    guests = event.get("ATTENDEE", [])
    guests = [str(g.params.get("CN") or re.sub("^mailto:", "", str(g), flags=re.I)) for g in (guests if isinstance(guests, list) else [guests])]
    text = {key: str(event.get(key.upper(), "")).strip() for key in ("summary", "location", "description", "url")}
    title = text["summary"] or said("Untitled")
    clock = [s.replace("T", " ")[:16] for s in shown]
    lines = [title, clock[0] if clock[0] == clock[1] else f"{clock[0]} → {clock[1]}", text["location"], ", ".join(guests)]
    return {"text": "\n".join(filter(None, lines)) + (f"\n\n{text['description']}" if text["description"] else ""),
            "title": title, "category": [str(c) for c in event.categories if str(c)], "place": text["location"], "start": shown[0], "end": shown[1],
            "calendar": name, "guests": guests, "url": text["url"], "description": text["description"]}


def occurrences(name: str, objects: list[bytes], now: datetime) -> dict[tuple[str, datetime], tuple[datetime, dict]]:
    found = {}
    for content in objects:
        try:
            for whole in Calendar.from_ical(content, multiple=True):
                for event in recurring_ical_events.of(whole, skip_bad_series=True).between(now - PAST, now + AHEAD):
                    if event.get("STATUS") != "CANCELLED":
                        start = moment(event.start)
                        found[str(event.get("UID", "")), start] = max(start, moment(event.end)), described(name, event)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as error:
            log.warning("%s: an event cannot be read: %s", name, error)
    if len(found) > MOST:
        log.warning("%s: over %d occurrences, the furthest are left out", name, MOST)
    return dict(sorted(found.items(), key=lambda item: item[0][1])[:MOST])


def ask(conn) -> None:
    """Orders the reading of each calendar when its time has come."""
    now = datetime.now(timezone.utc)
    for name in config.CALENDARS:
        known = conn.execute("""INSERT INTO calendars (name, asked_at) VALUES (%s, now()) ON CONFLICT (name) DO UPDATE SET asked_at = now()
                                WHERE calendars.asked_at IS NULL OR calendars.asked_at < now() - make_interval(secs => %s)
                                RETURNING held, saved_at""", (name, config.CALENDAR_SECONDS)).fetchone()
        if known:  # read whole every hour: what is near changes with time
            held = known["held"] if known["saved_at"] and now - known["saved_at"] < timedelta(hours=1) else ""
            queues.order(conn, queues.Task(f"calendar:{name}", "calendar", name, params={
                "held": held, "start": f"{now - PAST:%Y%m%dT%H%M%SZ}", "end": f"{now + AHEAD:%Y%m%dT%H%M%SZ}"}), light=True)


def on_answer(conn, name: str, answer: queues.Answer) -> None:
    """Saves what a calendar holds, and sets the next time of the workflows that wait for it."""
    if name not in config.CALENDARS:
        return
    conn.execute("UPDATE calendars SET problem = %s WHERE name = %s", (answer.error, name))
    if answer.status != "done":
        log.warning("%s cannot be read, its known events still start: %s", name, answer.error)
        return
    now, read = datetime.now(timezone.utc), json.loads(answer.result)
    if "objects" not in read:
        conn.execute("UPDATE calendars SET read_at = %s WHERE name = %s", (now, name))
        return
    found = occurrences(name, [text.encode() for text in read["objects"]], now)
    last = conn.execute("SELECT read_at FROM calendars WHERE name = %s", (name,)).fetchone()
    conn.execute("DELETE FROM occurrences WHERE calendar = %s", (name,))
    with conn.cursor() as cursor:
        cursor.executemany("INSERT INTO occurrences (calendar, uid, start_at, end_at, content) VALUES (%s, %s, %s, %s, %s)",
                           [(name, uid, start, end, Jsonb(content)) for (uid, start), (end, content) in found.items()])
    conn.execute("UPDATE calendars SET read_at = %s, saved_at = %s, held = %s WHERE name = %s", (now, now, read["held"], name))
    since = max(last["read_at"], now - CATCH_UP) if last and last["read_at"] else now
    # A time that has come and has not left yet stays as it is.
    for row in conn.execute("""SELECT t.*, w.graph FROM triggers t JOIN workflows w ON w.id = t.workflow_id
                               WHERE t.type = 'event' AND (t.next_at IS NULL OR t.next_at > %s) FOR UPDATE OF t""", (now,)).fetchall():
        node = node_of(row)
        if node.calendar == name:
            conn.execute("UPDATE triggers SET next_at = %s WHERE workflow_id = %s AND node_id = %s AND value = %s",
                         (next_at(conn, node, row["value"], since), row["workflow_id"], row["node_id"], row["value"]))


def node_of(trigger: dict) -> Node:
    return Node.model_validate(next(n for n in trigger["graph"]["nodes"] if n["id"] == trigger["node_id"]))


def chosen(node: Node, output: str) -> tuple[str, str, dict]:
    """(when, where, values) in SQL: the moment of an occurrence for this output, and the occurrences the node waits for."""
    _, _, which = node.value.partition("/")
    where = "TRUE" if not which else "content->'category' ? %(which)s" if which.startswith(CATEGORY) else "uid = %(which)s"
    when = "end_at" if output == END else "start_at - make_interval(mins => %(before)s::int)"
    return when, f"calendar = %(calendar)s AND {where}", {"calendar": node.calendar, "which": which.removeprefix(CATEGORY), "before": node.before()}


def next_at(conn, node: Node, output: str, after: datetime) -> datetime | None:
    when, where, values = chosen(node, output)
    return conn.execute(f"SELECT min({when}) AS at FROM occurrences WHERE {where} AND {when} > %(after)s", {**values, "after": after}).fetchone()["at"]


def due(conn, node: Node, output: str, since: datetime, until: datetime) -> list[dict]:
    """What to start: [{key, content}]. After an outage, an event missed several times leaves once."""
    when, where, values = chosen(node, output)
    return conn.execute(f"""SELECT * FROM (SELECT DISTINCT ON (uid) uid || '@' || extract(epoch FROM {when})::bigint AS key, content, {when} AS at FROM occurrences
                            WHERE {where} AND {when} BETWEEN %(since)s AND %(until)s ORDER BY uid, {when} DESC) found ORDER BY at, key""",
                        {**values, "since": since, "until": until}).fetchall()


def sample(conn, node: Node) -> dict | None:
    """To run by hand: the next occurrence, or else the last one."""
    _, where, values = chosen(node, START)
    found = conn.execute(f"""SELECT content FROM occurrences WHERE {where}
                             ORDER BY start_at < now(), abs(extract(epoch FROM start_at - now())) LIMIT 1""", values).fetchone()
    return found and found["content"]


def browse() -> dict:
    """What a node can choose: the events, with their next time, then the categories."""
    rows = db.query("""SELECT DISTINCT ON (calendar, uid) calendar, uid, content->>'title' AS title, content->'category' AS categories, start_at
                       FROM occurrences ORDER BY calendar, uid, start_at < now(), abs(extract(epoch FROM start_at - now()))""")
    problems = db.query("SELECT name, problem FROM calendars WHERE problem <> ''")
    return {"problems": {r["name"]: r["problem"] for r in problems if r["name"] in config.CALENDARS}, "events": [
        {"value": f"{r['calendar']}/{r['uid']}", "title": r["title"], "calendar": r["calendar"], "categories": r["categories"], "at": r["start_at"]}
        for r in sorted(rows, key=lambda r: (r["start_at"] < datetime.now(timezone.utc), r["start_at"])) if r["calendar"] in config.CALENDARS]}
