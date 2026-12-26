import { fieldName } from "./graph.js"
import { useContext, useEffect, useState } from "react"
import { api } from "./api.js"
import { LongText, TextInput } from "./fields.jsx"
import { Editor } from "./nodes.jsx"
import { Search } from "./pick.jsx"
import { settings, t } from "./settings.js"

/** A simple query: a source, and a text to find. null when it is richer than that. */
export function parseLogs(query) {
  const found = query.trim().match(/^\{(\w+)="([^"\\]*)"\}(?:\s*\|=\s*("(?:[^"\\]|\\.)*"))?$/)
  try {
    return found && { label: found[1], source: found[2], text: found[3] ? JSON.parse(found[3]) : "" }
  } catch {
    return null
  }
}
export const buildLogs = ({ label = settings.logLabel, source, text }) => `{${label}="${source}"}${text ? ` |= ${JSON.stringify(text)}` : ""}`

const SPANS = [["15", "15 min"], ["60", "1 h"], ["360", "6 h"], ["1440", "24 h"], ["10080", t("{n} d", { n: 7 })]]

/** The beginning of what the query would return now. */
export function Try({ kind, query, minutes = "60", ask = () => api(`try?${new URLSearchParams({ kind, query, minutes })}`) }) {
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
  const { value, params } = data
  const plan = parseLogs(value)
  const minutes = params.minutes || "60"
  if (!value) return <Search label={t("Search the logs of…")} empty={monitoring.logsError || t("Loading…")}
    pick={source => setValue(id, buildLogs({ source, text: "" }))}
    choices={[...known.filter(f => f.name === settings.logLabel).map(f => ({ value: `{{${f.name}}}`, title: t("From the start") })),
      ...monitoring.sources.map(name => ({ value: name, title: name }))]} />
  return <>
    {plan ? <label className="input input-sm w-full nodrag"><span className="label">{t("Text")}</span>
      <TextInput aria-label={t("Text to find")} value={plan.text} onChange={text => setValue(id, buildLogs({ ...plan, text }))} /></label>
      : <LongText value={value} onChange={text => setValue(id, text)} aria-label={t("{language} query", { language: "LogQL" })} title={t("{language} query", { language: "LogQL" })} className="font-mono is-short" spellCheck="false" />}
    <div className="flex items-center gap-2 text-sm">
      <select className="select select-sm flex-1 nodrag" aria-label={t("Period")} value={minutes}
        onChange={event => setData(id, { params: event.target.value === "60" ? {} : { minutes: event.target.value } })}>
        {!SPANS.some(([key]) => key === minutes) && <option value={minutes}>{minutes} min</option>}
        {SPANS.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
      </select>
      <button className="btn btn-xs btn-ghost nodrag" onClick={() => setValue(id, "")}>{t("Change")}</button>
    </div>
    <Try kind="logs" query={value} minutes={minutes} />
  </>
}
export const logsName = value => {
  const source = parseLogs(value)?.source
  return source?.startsWith("{{") ? t("from the start") : source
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
