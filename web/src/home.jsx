import { when } from "./api.js"
import { weekday } from "./fields.jsx"
import { FOLDER } from "./graph.js"
import { Icon, iconOf } from "./icons.jsx"
import { local, parseCron } from "./schedule.js"
import { settings, t } from "./settings.js"
import { useTouch } from "./touch.jsx"

const STATUS = { running: t("Running"), done: t("Done"), failed: t("Failed"), cancelled: t("Cancelled") }
const PAGE = 10 // workflows shown at once
const BARS = 14, STARTS = 2 // shown for each workflow

const two = number => String(number).padStart(2, "0")
const capital = text => text.charAt(0).toUpperCase() + text.slice(1)
/** 0 9 * * 1 -> Monday at 09:00 */
function rhythm(value) {
  const { mode, step, minute, hour, days, day } = parseCron(value), time = `${two(hour)}:${two(minute)}`
  if (mode === "custom") return `Cron ${value}`
  if (mode === "minutes") return t("Every {time}", { time: `${step} min` })
  if (mode === "hours") return step === 1 ? t("Every hour") : t("Every {time}", { time: `${step} h` })
  if (mode === "month") return t("Day {day} of the month at {time}", { day, time })
  if (mode === "days") return t("{days} at {time}", { days: step === 1 ? t("Every day") : t("Every {time}", { time: t("{n} d", { n: step }) }), time })
  const names = days.join() === "1,2,3,4,5" ? t("Monday to Friday") : days.length === 1 ? weekday(days[0], "long") : [...days].sort((a, b) => (a || 7) - (b || 7)).map(d => weekday(d, "short")).join(", ")
  return t("{days} at {time}", { days: capital(names), time })
}
/** What starts a workflow, in a few words. */
function startOf({ type, value }) {
  if (type === "cron") return rhythm(value)
  if (type === "date") return value.replace("T", " ")
  if (type === "signal") return `${t("Signal")} · ${value}`
  if (type === "kafka") return `${t("Topic")} · ${value}`
  if (type === "dbrows") return `${t("New rows")} · ${settings.databases.find(d => d.slug === value)?.name ?? value}`
  if (type === "alert") return `${t("Grafana alert")} · ${value.startsWith(FOLDER) ? value.slice(FOLDER.length) : value}`
  if (type === "failure") return t("Workflow")
  if (type === "in") return t("Called by a workflow")
  if (type === "event") return `${t("Calendar")} · ${settings.calendars.find(c => c.slug === value.split("/")[0])?.name ?? value.split("/")[0]}`
  return t("By hand")
}
function startsOf(starts) {
  const byItself = starts.filter(s => s.type !== "button")
  return [...new Map((byItself.length ? byItself : [{ type: "button", value: "" }]).map(s => [startOf(s), iconOf(s.type)]))]
}
function Starts({ of }) {
  const found = startsOf(of), shown = useTouch() ? 1 : STARTS
  return <small className="home-starts" title={found.map(([text]) => text).join(", ")}>{found.slice(0, shown).map(([text, icon]) => <span key={text}><Icon name={icon} className="size-3.5 shrink-0" /><span className="truncate">{text}</span></span>)}{found.length > shown && <span className="shrink-0">+{found.length - shown}</span>}</small>
}

/** The moment in the configured time zone: { day: "2026-12-26", time: "09:00", ahead: days from today }. */
function moment(date) {
  const [day, time] = local(new Date(date) - Date.now()).split("T")
  return { day, time, ahead: Math.round((new Date(day) - new Date(local().slice(0, 10))) / 86_400_000) }
}
const dayOf = ({ day, ahead }, style) => ahead === 0 ? t("Today") : ahead === 1 ? t("Tomorrow") : ahead === -1 ? t("Yesterday")
  : ahead > 1 && ahead < 7 ? capital(weekday(new Date(day).getUTCDay(), style)) : `${day.slice(8)}/${day.slice(5, 7)}`
function soon(date) {
  const minutes = Math.round((new Date(date) - Date.now()) / 60_000), at = moment(date)
  return minutes < 1 ? t("Now") : minutes < 60 ? t("in {n} min", { n: minutes }) : at.ahead === 0 ? at.time : `${dayOf(at, "short")} ${at.time}`
}
const past = date => { const at = moment(date); return at.ahead === 0 ? at.time : `${dayOf(at)} ${at.time}` }

const SQUARES = 24 // beyond, a sentence is shorter
/** A square for each thing the workers can do at once, by worker: full when one is being done. Then what waits for a place. */
function Places({ workers, places, busy, waiting }) {
  const text = [t("{n} of {all} busy", { n: busy, all: places }), waiting > 0 && t("{n} waiting", { n: waiting })].filter(Boolean).join(" · "), each = places / workers
  if (places > SQUARES) return text
  return <span className="home-places" role="img" aria-label={text} title={text}>
    {[...Array(workers)].map((_, w) => <span key={w}>{[...Array(each)].map((_, i) => <i key={i} className={w * each + i < busy ? "is-busy" : ""} />)}</span>)}
    {waiting > 0 && <b>+{waiting}</b>}</span>
}

function Health({ health: { database, engines, workers, places, busy, waiting, inbox } }) {
  const known = database !== null, left = n => n > 0 && t("{n} waiting", { n })
  const lines = [[t("Engine"), known && engines > 0, engines === 1 ? t("Running") : engines ? t("{n} running", { n: engines }) : t("Stopped"), !engines && left(inbox)],
    [t("Workers"), known && workers > 0, workers ? <Places {...{ workers, places, busy, waiting }} /> : t("None"), !workers && left(waiting)],
    [t("Database"), known, known ? `${database} ms` : t("Does not answer")]]
  return <ul className="home-box home-health" aria-label={t("Health")}>{lines.map(([label, fine, ...notes], i) => <li key={label}>
    <i className={`config-dot ${fine ? "is-fine" : known || i === 2 ? "is-wrong" : ""}`} /><span className="flex-1">{label}</span>
    <span className="home-note">{known || i === 2 ? notes.filter(Boolean).flatMap((note, n) => n ? [" · ", note] : [note]) : "?"}</span></li>)}</ul>
}

const Bars = ({ runs }) => <span className="home-bars" role="img" aria-label={`${t("Last runs")}: ${runs.map(s => STATUS[s]).join(", ") || t("None")}`}>
  {[...Array(BARS - runs.length).fill("none"), ...runs].map((status, i) => <i key={i} className={`is-${status}`} title={STATUS[status]} />)}</span>

/** The numbers of the pages, null where some are left out: 1 … 4 5 6 … 9 */
function around(at, pages) {
  const shown = [...Array(pages).keys()].filter(n => !n || n === pages - 1 || Math.abs(n - at) < 2)
  return shown.flatMap((n, i) => i && n - shown[i - 1] > 1 ? [null, n] : [n])
}

/** How many workflows use something, and which. */
export const Uses = ({ names }) => names.length ? <span className="inline-flex items-center gap-1.5" title={names.join("\n")} aria-label={`${t("Workflows that use it")}: ${names.length}`}><Icon name="workflow" />{names.length}</span> : "—"

/** Those with something not saved come first: nothing else leads to them. */
const withUnsaved = (rows, unsaved) => [...unsaved.map(one => ({ runs: [], workflows: [], ...rows.find(row => row.id === one.id), ...one })), ...rows.filter(row => !unsaved.some(one => one.id === row.id))]

/** The first page: what is wrong, the health, the workflows, what comes and what ran. */
export function Home({ found, problem, busy, open, create, load, turn, retry, unsaved, discard, page, setPage }) {
  const { health, workflows = [], failed = [], groups = [], coming = [], last = [] } = found ?? {}
  const rows = withUnsaved(workflows, unsaved.filter(u => !u.group)), pages = Math.max(1, Math.ceil(rows.length / PAGE)), at = Math.min(page, pages - 1)
  const teams = withUnsaved(groups, unsaved.filter(u => u.group))
  const Unsaved = ({ of }) => <><span className="badge badge-sm badge-warning badge-soft">{t("Not saved")}</span>
    <button className="home-discard btn btn-ghost btn-xs btn-circle" aria-label={t("Discard {name}", { name: of.name })} title={t("Discard what is not saved")} onClick={() => discard(of.key)}>✕</button></>
  const days = Map.groupBy(coming.map(c => ({ ...c, at: moment(c.next_at) })), c => c.at.day)
  const Name = ({ of, className = "" }) => <button className={`home-open truncate ${className}`} title={of.name} onClick={() => open(of.workflow_id ?? of.id)}>{of.name}</button>
  return <div className="home">
    <div className="flex items-center gap-2">
      <h1 className="text-xl font-semibold flex-1">Workflows</h1>
      <label className="btn btn-sm btn-ghost"><Icon name="upload" />{t("Import")}
        <input type="file" accept=".json,application/json" className="sr-only" aria-label={t("Import")} onChange={event => {
          const [file] = event.target.files
          event.target.value = "" // the same file can be chosen again
          if (file) load(file)
        }} /></label>
      <button className="btn btn-primary btn-sm" onClick={create}>{t("New workflow")}</button>
    </div>
    {problem && <div role="alert" className="alert alert-error">{problem}</div>}
    {settings.pluginProblems.map(({ file, text }) => <div key={file} role="alert" className="alert alert-warning">{t("Plug-in {file}: {text}", { file, text })}</div>)}
    {failed.map(run => <div key={run.id} role="alert" className="home-box home-failed"><Icon name="warning" className="size-4 shrink-0" />
      <p title={run.error}><b>{run.name}</b> {t("failed")} <span className="home-note">· {past(run.created_at)}{run.error && ` · ${run.error}`}</span></p>
      <button className="btn btn-sm" onClick={() => open(run.workflow_id)}>{t("Open")}</button>
      {run.nodes.length > 0 && <button className="btn btn-sm" title={t("Only what failed, with the same input")} disabled={busy} onClick={() => retry(run)}>{t("Retry")}</button>}</div>)}
    {health && <Health health={health} />}
    {!found ? !problem && <p>{t("Loading…")}</p> : health.database !== null && <div className="home-parts">
      <div className="grid gap-5 min-w-0"><div className="home-box">{!rows.length ? <p className="p-4">{t("No workflow")}</p> : <div className="home-line home-head"><span /><span /><span>{t("Last run")}</span><span className="home-next">{t("Next")}</span><span /></div>}
        {rows.slice(at * PAGE, (at + 1) * PAGE).map(w => <div key={w.id} className={`home-line ${w.enabled ? "" : "is-off"}`}>
          <span className="home-icon"><Icon name="workflow" /></span>
          <span className="home-name"><Name of={w} className="font-semibold" /><Starts of={w.starts} /></span>
          <span className="home-last"><Bars runs={w.runs} />{w.key ? <Unsaved of={w} /> : <time title={w.last_at ? when(w.last_at) : undefined}>{w.last_at ? past(w.last_at) : "—"}</time>}</span>
          <span className="home-next" title={w.next_at ? when(w.next_at) : undefined}>{w.next_at ? soon(w.next_at) : "—"}</span>
          {w.callers ? <Uses names={w.callers} /> : w.enabled !== undefined ? <input type="checkbox" className="toggle toggle-success toggle-sm" aria-label={t("{name}: on", { name: w.name })} checked={w.enabled} disabled={busy} onChange={() => turn(w)} /> : <span />}
        </div>)}
        {pages > 1 && <nav className="home-pages" aria-label={t("Pages")}><span className="flex-1 home-note">{at * PAGE + 1}–{Math.min((at + 1) * PAGE, rows.length)} / {rows.length}</span>
          <button className="btn btn-sm btn-ghost btn-square" aria-label={t("Previous page")} disabled={!at} onClick={() => setPage(at - 1)}>‹</button>
          {around(at, pages).map((n, i) => n === null ? <span key={`gap${i}`} className="home-page">…</span> : <button key={n} className={`home-page btn btn-sm btn-square ${n === at ? "btn-active" : "btn-ghost"}`} aria-current={n === at ? "page" : undefined} onClick={() => setPage(n)}>{n + 1}</button>)}
          <button className="btn btn-sm btn-ghost btn-square" aria-label={t("Next page")} disabled={at === pages - 1} onClick={() => setPage(at + 1)}>›</button></nav>}</div>
      {teams.length > 0 && <section><h2 className="font-semibold mb-2">{t("Groups")}</h2><div className="home-box">{teams.map(g => <div key={g.id} className="home-line is-group">
        <span className="home-icon is-group"><Icon name="group" /></span><button className="home-open truncate font-semibold" onClick={() => open(`group-${g.id}`)}>{g.name}</button><span className="home-last">{g.key && <Unsaved of={g} />}<Uses names={g.workflows} /></span></div>)}</div></section>}</div>
      <div className="home-side">
        <section className="home-box"><h2>{t("Coming up")}</h2>{!coming.length ? <p className="home-note">{t("Nothing planned")}</p>
          : [...days].map(([day, items]) => <div key={day}><h3>{dayOf(items[0].at, "long")}</h3><ul>{items.map((c, i) => <li key={i}><time>{c.at.time}</time><Name of={c} /></li>)}</ul></div>)}</section>
        <section className="home-box"><h2>{t("Last runs")}</h2>{!last.length ? <p className="home-note">{t("None")}</p>
          : <ul>{last.map(run => <li key={run.id}><i className={`config-dot is-${run.status}`} title={STATUS[run.status]} /><time title={when(run.created_at)}>{moment(run.created_at).ahead ? dayOf(moment(run.created_at)) : moment(run.created_at).time}</time><Name of={run} /></li>)}</ul>}</section>
      </div>
    </div>}
  </div>
}
