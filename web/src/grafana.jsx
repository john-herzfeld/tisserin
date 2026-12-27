import { fieldName } from "./graph.js"
import { useContext, useEffect, useState } from "react"
import { api } from "./api.js"
import { LongText, TextInput } from "./fields.jsx"
import { Editor } from "./nodes.jsx"
import { Search } from "./pick.jsx"
import { settings, t } from "./settings.js"

// The level Loki finds is missing from many lines: those are read. Its "info" lines may talk about errors without being one.
const ERRORS = ' | detected_level!~"trace|debug|info|warn" |~ "(?i)(error|exception|traceback|fatal|critical|panic)"'
const escaped = text => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
/** A simple query: a source, or the group of those whose name holds a text; only the errors or not; a text to find. null when it is richer than that. */
export function parseLogs(query) {
  const found = query.trim().replace(ERRORS, "").match(/^\{(\w+)(=~?)("(?:[^"\\]|\\.)*")\}(?:\s*\|=\s*("(?:[^"\\]|\\.)*"))?$/)
  try {
    if (!found) return null
    const wanted = JSON.parse(found[3]), plan = { label: found[1], errors: query.includes(ERRORS), text: found[4] ? JSON.parse(found[4]) : "" }
    if (found[2] === "=") return { ...plan, source: wanted, group: "" }
    const group = wanted.match(/^\(\?i\)\.\*(.+)\.\*$/)?.[1].replace(/\\(.)/g, "$1")
    return group && wanted === `(?i).*${escaped(group)}.*` ? { ...plan, source: "", group } : null
  } catch {
    return null
  }
}
export const buildLogs = ({ label = settings.logLabel, source, group, errors, text }) =>
  `{${label}${group ? `=~${JSON.stringify(`(?i).*${escaped(group)}.*`)}` : `=${JSON.stringify(source)}`}}${errors ? ERRORS : ""}${text ? ` |= ${JSON.stringify(text)}` : ""}`

const SPANS = [["15", "15 min"], ["60", "1 h"], ["360", "6 h"], ["1440", "24 h"], ["10080", t("{n} d", { n: 7 })]]

/** The beginning of what the query would return now. */
export function Try({ kind, query, minutes = "60", count = "", ask = () => api(`try?${new URLSearchParams({ kind, query, minutes, count })}`) }) {
  const [result, setResult] = useState(null)
  const attempt = async () => {
    if (result !== null) return setResult(null)
    setResult("…")
    const answer = await ask().catch(error => ({ text: error.message }))
    setResult(answer.text)
  }
  return <>
    <button className="btn btn-xs btn-ghost nodrag" disabled={!query.trim()} onClick={attempt}>{result === null ? t("Test") : t("Close")}</button>
    {result !== null && <pre className="query-result nodrag nowheel" aria-label={t("Result")}>{result}</pre>}
  </>
}

export function LogsField({ id, data }) {
  const { monitoring, known, setValue, setData } = useContext(Editor)
  const [searching, setSearching] = useState(false)
  const { value, params } = data
  const plan = parseLogs(value), minutes = params.minutes || "60", count = params.count ?? ""
  const set = change => setData(id, { params: Object.fromEntries(Object.entries({ ...params, ...change }).filter(([, chosen]) => chosen)) })
  const written = change => buildLogs({ ...plan, label: settings.logLabel, source: "", group: "", ...change })
  const inGroup = group => monitoring.sources.filter(name => name.toLowerCase().includes(group.toLowerCase())).length
  const groupName = (group, size = inGroup(group)) => ({ value: written({ group }), title: t("All with “{text}”", { text: group }), note: size || "" })
  if (!value || searching) return <Search label={t("Search the logs of…")} empty={monitoring.logsError || t("Loading…")} cancel={() => setSearching(false)}
    pick={query => { setValue(id, query); setSearching(false) }} all={text => inGroup(text) > 1 && groupName(text)}
    choices={[...known.filter(f => f.name === settings.logLabel).map(f => ({ value: written({ source: `{{${f.name}}}` }), title: t("From the start") })),
      ...monitoring.sources.map(name => ({ value: written({ source: name }), title: name }))]} />
  const shown = plan?.group ? [groupName(plan.group).title, groupName(plan.group).note].filter(Boolean).join(" · ") : logsName(value) ?? "LogQL"
  return <>
    <button className="select select-sm w-full nodrag" aria-label={t("Source")} title={shown} aria-expanded="false" onClick={() => setSearching(true)}><span className="truncate">{shown}</span></button>
    {!plan && <LongText value={value} onChange={text => setValue(id, text)} aria-label={t("{language} query", { language: "LogQL" })} title={t("{language} query", { language: "LogQL" })} className="font-mono is-short" spellCheck="false" />}
    <div className="flex gap-2">
      {plan && <select className="select select-sm flex-1 min-w-0 nodrag" aria-label={t("Level")} value={plan.errors ? "errors" : ""} onChange={event => setValue(id, buildLogs({ ...plan, errors: !!event.target.value }))}>
        <option value="">{t("Everything")}</option><option value="errors">{t("Errors")}</option>
      </select>}
      <select className="select select-sm flex-1 min-w-0 nodrag" aria-label={t("Period")} value={minutes} onChange={event => set({ minutes: event.target.value === "60" ? "" : event.target.value })}>
        {!SPANS.some(([key]) => key === minutes) && <option value={minutes}>{minutes} min</option>}
        {SPANS.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
      </select>
    </div>
    {plan && <label className="input input-sm w-full nodrag"><span className="label">{t("Text")}</span>
      <TextInput aria-label={t("Text to find")} value={plan.text} onChange={text => setValue(id, buildLogs({ ...plan, text }))} /></label>}
    <div className="flex flex-wrap items-center gap-2">
      <select className="select select-sm flex-1 min-w-0 nodrag" aria-label={t("Output")} value={count} onChange={event => set({ count: event.target.value })}>
        <option value="">{t("Lines")}</option><option value="source">{t("Count per source")}</option>
      </select>
      <Try key={`${value} ${minutes} ${count}`} kind="logs" query={value} minutes={minutes} count={count} />
    </div>
  </>
}
export const logsName = value => {
  const plan = parseLogs(value)
  return plan?.source.startsWith("{{") ? t("from the start") : plan?.source || plan?.group
}

/** A metric, with an optional filter { label, wanted } and period. null when the query is richer than that. */
export function parseMetric(query) {
  const [, , span, rest] = query.trim().match(/^(sum without \(instance\) \(increase\((?=.*\[(\w+)\]\)\)$))?(.*?)(?:\[\w+\]\)\))?$/) ?? []
  const found = rest?.match(/^([a-zA-Z_:][\w:]*)(?:\{(\w+)=("(?:[^"\\]|\\.)*")\})?$/)
  const plan = found && { name: found[1], label: found[2] ?? "", wanted: found[3] ? JSON.parse(found[3]) : "", span: span ?? "" }
  return plan && buildMetric(plan) === query.trim() ? plan : null
}
export function buildMetric({ name, label, wanted, span }) {
  const series = `${name}${label ? `{${label}=${JSON.stringify(wanted)}}` : ""}`
  // Something restarted may come back as another instance: its counters add up.
  return span ? `sum without (instance) (increase(${series}[${span}]))` : series
}
/** http_requests_total -> Http requests */
const metricTitle = name => name.replace(/_total$/, "").replaceAll("_", " ").replace(/^./, c => c.toUpperCase())
export const metricName = value => {
  const plan = parseMetric(value)
  return plan && metricTitle(plan.name)
}

export const metricSummary = value => {
  const plan = parseMetric(value)
  return plan ? [plan.wanted, PERIODS.find(([k]) => k && k === plan.span)?.[1] ?? plan.span].filter(Boolean).join(", ") : value
}

/** What the server returns, or null while it loads; { error } when it refuses. */
export function useApi(path) {
  const [answer, setAnswer] = useState(null)
  useEffect(() => {
    if (!path) return
    let current = true
    setAnswer(null)
    api(path).catch(error => ({ error: error.message })).then(found => current && setAnswer(found))
    return () => { current = false }
  }, [path])
  return answer
}

const PERIODS = [["", t("Total")], ...[["1h", "1 h"], ["24h", "24 h"], ["7d", t("{n} d", { n: 7 })]].map(([key, time]) => [key, t("Increase over {time}", { time })])]
function MetricPlan({ plan, change }) {
  const { known } = useContext(Editor)
  const labels = useApi(`metrics/${plan.name}`)
  const all = useApi("metrics")
  const isCounter = plan.span || Array.isArray(all) && all.find(m => m.name === plan.name)?.counter
  const key = (label, wanted) => JSON.stringify([label, wanted])
  const options = Object.entries(labels && !labels.error ? labels : {}).flatMap(([label, values]) => [
    ...known.some(f => f.name === label) ? [[key(label, `{{${label}}}`), `${fieldName(label)}: ${t("from the start")}`]] : [],
    ...values.map(v => [key(label, v), `${fieldName(label)}: ${v}`])])
  const current = plan.label ? key(plan.label, plan.wanted) : ""
  return <>
    {(options.length > 0 || current) && <select className="select select-sm w-full nodrag" aria-label={t("Filter")} value={current} onChange={event => {
      const [label, wanted] = event.target.value ? JSON.parse(event.target.value) : ["", ""]
      change({ ...plan, label, wanted })
    }}>
      <option value="">{t("All")}</option>
      {current && !options.some(([k]) => k === current) && <option value={current}>{fieldName(plan.label)}: {plan.wanted}</option>}
      {options.map(([k, text]) => <option key={k} value={k}>{text}</option>)}
    </select>}
    {isCounter && <select className="select select-sm w-full nodrag" aria-label={t("Period")} value={plan.span} onChange={event => change({ ...plan, span: event.target.value })}>
      {!PERIODS.some(([k]) => k === plan.span) && <option value={plan.span}>{plan.span}</option>}
      {PERIODS.map(([k, text]) => <option key={k} value={k}>{text}</option>)}
    </select>}
  </>
}

function MetricSearch({ pick, cancel }) {
  const found = useApi("metrics")
  return <Search label={t("Search for a metric")} empty={found?.error || t("Loading…")} cancel={cancel}
    pick={name => pick(buildMetric({ name, span: found.find(m => m.name === name).counter ? "1h" : "" }))}
    choices={Array.isArray(found) ? found.map(({ name, help }) => ({ value: name, title: metricTitle(name), detail: `${name} ${help}`, hint: `${name}\n${help}` })) : []} />
}

export function MetricField({ id, value }) {
  const { setValue } = useContext(Editor)
  const [mode, setMode] = useState("") // "search" or "query", chosen by hand
  const plan = parseMetric(value)
  if (mode === "search" || !value && mode !== "query") return <>
    <MetricSearch pick={query => { setValue(id, query); setMode("") }} cancel={() => setMode("")} />
    <button className="btn btn-xs btn-ghost nodrag" onClick={() => setMode("query")}>PromQL</button>
  </>
  const change = <button className="btn btn-xs btn-ghost nodrag" onClick={() => setMode("search")}>{t("Change")}</button>
  if (plan && mode !== "query") return <>
    <MetricPlan key={plan.name} plan={plan} change={next => setValue(id, buildMetric(next))} />
    {change}
    <Try key={value} kind="metric" query={value} />
  </>
  return <>
    {change}
    <LongText value={value} onChange={text => setValue(id, text)} onFocus={() => setMode("query")} aria-label={t("{language} query", { language: "PromQL" })} title={t("{language} query", { language: "PromQL" })}
      className="font-mono is-short" spellCheck="false" />
    <Try kind="metric" query={value} />
  </>
}
