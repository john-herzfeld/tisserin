import { useContext, useState } from "react"
import { TextInput } from "./fields.jsx"
import { useApi } from "./grafana.jsx"
import { Editor } from "./nodes.jsx"
import { Search } from "./pick.jsx"
import { t } from "./settings.js"

/** What can be read in a message: [[path, value]]. A list is read item by item, as the engine does. */
export function pathsOf(body, path = "") {
  if (Array.isArray(body) && body[0] && typeof body[0] === "object") return pathsOf(body[0], path)
  if (!body || typeof body !== "object" || Array.isArray(body)) return path ? [[path, Array.isArray(body) ? body.join(", ") : String(body ?? "")]] : []
  return Object.entries(body).filter(([key]) => key && !key.includes(".")).flatMap(([key, inner]) => pathsOf(inner, path ? `${path}.${key}` : key))
}

const RESERVED = ["id", "at", "labels", "text"] // text is what goes to the next node: only when asked for
const clean = name => name.replace(/[^\p{L}\p{N}_]/gu, "_")
/** order.id -> order_id: the shortest name that is free. */
export function nameFor(path, taken) {
  const parts = path.split(".").filter(part => !/^\d+$/.test(part)).map(clean)
  let name = parts.pop() ?? "field"
  const busy = () => RESERVED.includes(name) || taken.includes(name)
  while (busy() && parts.length) name = `${parts.pop()}_${name}`
  if (RESERVED.includes(name)) name = `message_${name}`
  const base = name
  for (let n = 2; busy(); n++) name = `${base}_${n}`
  return name
}

function TopicSearch({ pick, cancel }) {
  const found = useApi("topics")
  return <Search label={t("Search for a topic")} empty={found?.error || (found ? t("None") : t("Loading…"))} pick={pick} cancel={cancel}
    choices={Array.isArray(found) ? found.map(name => ({ value: name, title: name })) : []} />
}

const problemOf = found => !found ? t("Loading…") : found.error || t("No message in this topic.")

function PathSearch({ topic, pick, cancel }) {
  const found = useApi(`topics/${topic}`)
  return <Search label={t("Search for a field")} pick={pick} cancel={cancel}
    empty={found && "message" in found ? t("This message is not JSON.") : problemOf(found)}
    choices={pathsOf(found?.message).map(([path, value]) => ({ value: path, title: path, detail: value, hint: value.slice(0, 500), note: value.length > 20 ? `${value.slice(0, 20)}…` : value }))} />
}

function LastMessage({ topic }) {
  const found = useApi(`topics/${topic}`)
  return <pre className="query-result nodrag nowheel" aria-label={t("Last message")}>
    {found && "message" in found ? typeof found.message === "string" ? found.message : JSON.stringify(found.message, null, 2) : problemOf(found)}</pre>
}

/** A name, and where its value is in the message. */
function Line({ name, path, isFree, rename, move, remove }) {
  const [draft, setDraft] = useState(null) // a name that cannot be used yet stays in the field
  return <div className="flex items-center gap-1">
    <input className="input input-sm flex-1 min-w-0 nodrag" aria-label={t("Name")} placeholder={t("Name")} value={draft ?? name} onBlur={() => setDraft(null)}
      onChange={event => { const next = clean(event.target.value); setDraft(next); if (next && isFree(next)) rename(next) }} />
    <TextInput className="input input-sm flex-1 min-w-0 font-mono nodrag" aria-label={t("Path")} placeholder="order.id" value={path} onChange={move} />
    <button className="btn btn-xs btn-ghost nodrag" aria-label={t("Remove {name}", { name })} onClick={remove}>✕</button>
  </div>
}

export function KafkaField({ id, data: { value, params } }) {
  const { setValue, setData } = useContext(Editor)
  const [mode, setMode] = useState("") // "topic", "field" or "message"
  const fields = Object.entries(params)
  const names = Object.keys(params)
  const save = next => setData(id, { params: Object.fromEntries(next) })
  const replace = (at, line) => save(fields.map((field, i) => i === at ? line : field))
  const add = (path = "") => { save([...fields, [nameFor(path || "field", names), path]]); setMode("") }
  if (!value || mode === "topic") return <TopicSearch pick={topic => { setValue(id, topic); setMode("") }} cancel={() => setMode("")} />
  const toggle = wanted => setMode(mode === wanted ? "" : wanted)
  return <>
    {fields.map(([name, path], i) => <Line key={i} name={name} path={path} isFree={next => next === name || !names.includes(next)}
      rename={next => replace(i, [next, path])} move={next => replace(i, [name, next])} remove={() => save(fields.filter((_, at) => at !== i))} />)}
    <div className="flex flex-wrap items-center gap-1">
      {fields.length < 20 && <button className="btn btn-xs nodrag" aria-label={t("Add a field")} onClick={() => toggle("field")}>+ {t("Field")}</button>}
      <button className="btn btn-xs btn-ghost nodrag" onClick={() => toggle("message")}>{t("Last message")}</button>
      <button className="btn btn-xs btn-ghost nodrag" onClick={() => setMode("topic")}>{t("Change")}</button>
    </div>
    {mode === "field" && <>
      <PathSearch topic={value} pick={add} cancel={() => setMode("")} />
      <button className="btn btn-xs btn-ghost nodrag" onClick={() => add()}>{t("Path")}</button>
    </>}
    {mode === "message" && <LastMessage topic={value} />}
  </>
}
