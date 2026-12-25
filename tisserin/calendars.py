"""The calendars declared with TISSERIN_CALENDAR_<NAME>: read regularly, their events are kept here, so that a calendar that
does not answer delays nothing. A CalDAV calendar, or any address that gives an iCalendar file."""
import hashlib
import logging
import re
from datetime import date, datetime, timedelta, timezone
from xml.etree import ElementTree

import httpx
import recurring_ical_events
from icalendar import Calendar
from psycopg.types.json import Jsonb

from . import config, db
from .config import ZONE, Target
from .graph import CATEGORY, END, START, Node
from .i18n import said
from .web import MAX_BYTES, SECONDS

log = logging.getLogger("tisserin.calendars")
PAST, AHEAD = timedelta(days=35), timedelta(days=400)
MOST = 5000  # occurrences kept for a calendar
CATCH_UP = timedelta(minutes=10)  # an event added a little late still starts
seen: dict[str, tuple[str, datetime]] = {}  # calendar: what it held, and when that was saved
problems: dict[str, str] = {}
QUERY = """<?xml version="1.0"?><c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop><c:calendar-data/></d:prop>
<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT"><c:time-range start="{start}" end="{end}"/></c:comp-filter></c:comp-filter></c:filter>
</c:calendar-query>"""


def fetch(target: Target, now: datetime) -> list[bytes]:
    """The iCalendar objects. An address in .ics is a file; any other, a CalDAV calendar."""
    is_file = target.url.split("?")[0].endswith(".ics") or "?" in target.url
    span = {"start": now - PAST, "end": now + AHEAD}
    with httpx.stream("GET" if is_file else "REPORT", target.url, timeout=SECONDS, follow_redirects=is_file,
                      headers={"user-agent": "tisserin", **({} if is_file else {"depth": "1", "content-type": "application/xml"}), **target.headers},
                      content=None if is_file else QUERY.format(**{k: f"{v:%Y%m%dT%H%M%SZ}" for k, v in span.items()})) as answer:
        if not answer.is_success:
            raise ValueError(f"HTTP {answer.status_code}")
        content = b""
        for chunk in answer.iter_bytes():
            content += chunk
            if len(content) > 10 * MAX_BYTES:
                raise ValueError("calendar over 9 MB")
    if is_file:
        return [content]
    return [found.text.encode() for found in ElementTree.fromstring(content).iter("{urn:ietf:params:xml:ns:caldav}calendar-data") if found.text]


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


def refresh() -> None:
    """Reads every calendar, and sets the next time of the workflows that wait for it."""
    for name, target in config.CALENDARS.items():
        now = datetime.now(timezone.utc)
        try:
            objects = fetch(target, now)
            problems.pop(name, None)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, ElementTree.ParseError) as error:
            problems[name] = str(error) or type(error).__name__
            log.warning("%s cannot be read, its known events still start: %s", name, problems[name])
            continue
        held = hashlib.sha256(b"\0".join(sorted(objects))).hexdigest()
        if name in seen and seen[name][0] == held and now - seen[name][1] < timedelta(hours=1):
            db.query("UPDATE calendars SET read_at = %s WHERE name = %s", now, name)
            continue
        found = occurrences(name, objects, now)
        with db.pool.connection() as conn:
            last = conn.execute("SELECT read_at FROM calendars WHERE name = %s", (name,)).fetchone()
            conn.execute("DELETE FROM occurrences WHERE calendar = %s", (name,))
            with conn.cursor() as cursor:
                cursor.executemany("INSERT INTO occurrences (calendar, uid, start_at, end_at, content) VALUES (%s, %s, %s, %s, %s)",
                                   [(name, uid, start, end, Jsonb(content)) for (uid, start), (end, content) in found.items()])
            conn.execute("INSERT INTO calendars (name, read_at) VALUES (%s, %s) ON CONFLICT (name) DO UPDATE SET read_at = excluded.read_at", (name, now))
            since = max(last["read_at"], now - CATCH_UP) if last else now
            # A time that has come and has not left yet stays as it is.
            for row in conn.execute("""SELECT t.*, w.graph FROM triggers t JOIN workflows w ON w.id = t.workflow_id
                                       WHERE t.type = 'event' AND (t.next_at IS NULL OR t.next_at > %s) FOR UPDATE OF t""", (now,)).fetchall():
                node = node_of(row)
                if node.calendar == name:
                    conn.execute("UPDATE triggers SET next_at = %s WHERE workflow_id = %s AND node_id = %s AND value = %s",
                                 (next_at(conn, node, row["value"], since), row["workflow_id"], row["node_id"], row["value"]))
        seen[name] = held, now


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
    return {"problems": problems, "events": [
        {"value": f"{r['calendar']}/{r['uid']}", "title": r["title"], "calendar": r["calendar"], "categories": r["categories"], "at": r["start_at"]}
        for r in sorted(rows, key=lambda r: (r["start_at"] < datetime.now(timezone.utc), r["start_at"])) if r["calendar"] in config.CALENDARS]}
