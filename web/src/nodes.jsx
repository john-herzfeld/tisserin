import { Handle, Position, useUpdateNodeInternals } from "@xyflow/react"
import { createContext, useContext, useEffect } from "react"
import { CronField, DateField, LongText, TextInput } from "./fields.jsx"
import { ActionSettings, fieldName, FilterField, GroupField } from "./gates.jsx"
import { LogsField, logsName, MetricField, metricName, metricSummary } from "./grafana.jsx"
import { appName, choicesFor, FAMILIES, familyOf, isData, outputsOf, TYPES } from "./graph.js"
import { Picker } from "./pick.jsx"
import { parseCron } from "./schedule.js"
import { t } from "./settings.js"
import { Sheet, useTouch } from "./touch.jsx"

export const Editor = createContext(null)

const PLAY = "▶\uFE0E" // as text, not as an emoji
export const STEPS = {
  waiting: [t("Waiting"), "badge-ghost"], queued: [t("Queued"), "badge-ghost"], sent: [t("Running"), "badge-info"],
  done: [t("Done"), "badge-success"], failed: [t("Failed"), "badge-error"], skipped: [t("Stopped"), "badge-ghost"] }

function Socket({ type, name, kind, label, style }) {
  return (
    <div className={`socket-row ${type === "source" ? "justify-end" : ""}`} style={style}
      onClick={event => event.target.closest(".react-flow__handle") && event.stopPropagation()}>{/* linking is not selecting */}
      {label && <span className="socket-label" title={label}>{label}</span>}
      <Handle type={type} id={name || undefined} position={type === "source" ? Position.Right : Position.Left} className={`socket-${kind}`} />
    </div>
  )
}

function Field({ id, type, data }) {
  const { setValue, setData } = useContext(Editor)
  const { value } = data
  const typed = { value, onChange: text => setValue(id, text), "aria-label": TYPES[type].label }
  switch (type) {
    case "cron": return <CronField {...typed} />
    case "date": return <DateField {...typed} />
    case "prompt": return <LongText {...typed} title="Prompt" />
    case "json": return <LongText {...typed} title="JSON" className="font-mono" spellCheck="false" />
    case "http": return <TextInput {...typed} type="url" className="input input-sm w-full nodrag" placeholder="https://…" />
    case "logs": return <LogsField id={id} data={data} />
    case "metric": return <MetricField id={id} value={value} />
    case "filter": return <FilterField id={id} data={data} />
    case "group": return <GroupField id={id} value={value} />
    case "union": return <label className="label text-xs whitespace-normal nodrag">
      <input type="checkbox" className="checkbox checkbox-xs" checked={data.wait} onChange={event => setData(id, { wait: event.target.checked })} />
      {t("Wait")}
    </label>
    case "action": return <><Picker id={id} type={type} value={value} /><ActionSettings id={id} name={value} params={data.params} /></>
    default: return <Picker id={id} type={type} value={value} />
  }
}

/** A node has the name of what was chosen in it. */
function nameOf(type, value, editor) {
  const { label } = TYPES[type]
  if (type === "logs") return logsName(value) ?? label
  if (type === "metric") return metricName(value) ?? label
  const chosen = choicesFor(type, value, editor).find(c => c.value === value)?.title
  if (chosen || !["signal", "action", "alert", "agent"].includes(type) || !value) return chosen ?? label
  return ["signal", "action"].includes(type) && !value.includes(".") ? appName(value) : value
}

const two = number => String(number).padStart(2, "0")
/** The setting of a node in a line, when its fields are in the sheet. */
function summary(type, { value, params }) {
  if (type === "cron") {
    const { mode, step, hour, minute } = parseCron(value)
    return mode === "custom" ? value : mode === "minutes" ? `${step} min` : mode === "hours" ? `${step} h`
      : `${{ days: step === 1 ? t("Every day") : t("{n} d", { n: step }), week: t("Week"), month: t("Month") }[mode]}, ${two(hour)}:${two(minute)}`
  }
  if (type === "date") return value.replace("T", " ")
  if (type === "group") return `${value} min`
  if (type === "filter") return params.field ? `${fieldName(params.field)}: ${value}` : ""
  if (type === "metric") return metricSummary(value)
  return ["prompt", "json", "http"].includes(type) ? value : ""
}

function launchable(id, type, value, editor) {
  return familyOf(type, value) === "time" || isData(type) && !editor.inputs.has(id)
    || ["signal", "alert"].includes(type) && choicesFor(type, value, editor).some(c => c.value === value)
}

/** With a finger: all that can be done with the selected node. */
export function NodeSheet({ node: { id, type, data }, close, duplicate }) {
  const editor = useContext(Editor)
  const step = editor.steps[id]
  return (
    <Sheet title={nameOf(type, data.value, editor)} color={FAMILIES[familyOf(type, data.value)].color} close={close}>
      <Field key={id} id={id} type={type} data={data} />
      {editor.errors.filter(e => e.node === id).map(e => <p key={e.text} className="text-error">{e.text}</p>)}
      <div className="flex flex-wrap gap-2 pt-2">
        {launchable(id, type, data.value, editor) && <button className="btn flex-1" disabled={editor.busy} onClick={() => editor.launch(id, type === "alert" ? "firing" : "")}>{t("Run")}</button>}
        {step?.url && <a className="btn flex-1" href={step.url} target="_blank" rel="noreferrer">{t("Open")}</a>}
        <button className="btn flex-1" onClick={duplicate}>{t("Duplicate")}</button>
        <button className="btn btn-error btn-outline flex-1" onClick={() => editor.remove(id)}>{t("Delete")}</button>
      </div>
    </Sheet>
  )
}

function Card({ id, type, data, selected }) {
  const editor = useContext(Editor)
  const touch = useTouch()
  const { errors, steps, inputs, launch, remove, setData, busy } = editor
  const problems = errors.filter(e => e.node === id)
  const step = steps[id]
  const hasInput = inputs.has(id)
  const { inputs: entries } = TYPES[type]
  const { collapsed, value } = data
  const family = familyOf(type, value)
  const isStatic = isData(type) && !hasInput
  const outputs = Object.keys(outputsOf(type))
  const isSignal = type === "signal" || type === "alert"
  const canLaunch = launchable(id, type, value, editor)
  const sent = isStatic ? "data" : "data-trigger"
  const updateInternals = useUpdateNodeInternals()
  const shape = `${collapsed} ${outputs.join()}`
  useEffect(() => updateInternals(id), [id, shape, updateInternals])

  const name = nameOf(type, value, editor)
  const place = (index, count) => ({ position: "absolute", insetInline: 0, top: `${(index + 1) * 100 / (count + 1)}%`, height: 0, padding: 0, minHeight: 0 })
  return (
    <div data-node={id} style={{ "--family": FAMILIES[family].color }}
      className={`planner-node ${["prompt", "json"].includes(type) ? "is-wide" : ""} ${problems.length ? "is-wrong" : ""} ${selected ? "is-selected" : ""}`}>
      <div className={`node-header ${collapsed ? "rounded-b-md" : ""}`} onDoubleClick={() => touch || setData(id, { collapsed: !collapsed })}>
        {!touch && <button className="node-button nodrag" aria-label={collapsed ? t("Expand this node") : t("Collapse this node")} aria-expanded={!collapsed}
          onClick={() => setData(id, { collapsed: !collapsed })}>{collapsed ? "▸" : "▾"}</button>}
        <span className="truncate flex-1" title={name}>{name}</span>
        {step && <a className={`badge badge-xs ${STEPS[step.status][1]}`} title={step.error || t("Last run")}
          href={step.url || undefined} target="_blank" rel="noreferrer">{STEPS[step.status][0]}</a>}
        {canLaunch && !touch && <button className="node-button nodrag" disabled={busy} onClick={() => launch(id, type === "alert" ? "firing" : "")} aria-label={t("Run")}
          title={isSignal ? t("Replay the last one") : t("Run")}>{PLAY}</button>}
        {!touch && <button className="node-button nodrag" aria-label={t("Delete this node")} onClick={() => remove(id)}>✕</button>}
        {collapsed && <>
          {outputs.map((output, i) => <Socket key={output} type="source" name={output} kind={sent} style={place(i, outputs.length)} />)}
          {Object.entries(entries).map(([input, [, kind]], i, every) =>
            <Socket key={input} type="target" name={input} kind={kind} style={place(i, every.length)} />)}
        </>}
      </div>
      {!collapsed && <div className="py-1.5 space-y-1">
        {outputs.map(output => <Socket key={output} type="source" name={output} kind={sent}
          label={outputsOf(type)[output] ?? { agent: t("Answer"), action: t("Result"), cron: t("Time"), date: t("Time"), logs: t("Lines"), metric: t("Values") }[type] ?? t("Data")} />)}
        {touch ? <p className="px-3.5 truncate opacity-70">{summary(type, data)}</p>
          : <div className="px-3 space-y-1"><Field id={id} type={type} data={data} /></div>}
        {Object.entries(entries).map(([input, [title, kind]]) => <Socket key={input} type="target" name={input} kind={kind} label={title} />)}
      </div>}
      {problems.map(e => <p key={e.text} className="px-3 pb-1.5 text-xs text-error">{e.text}</p>)}
    </div>
  )
}

export const nodeTypes = Object.fromEntries(Object.keys(TYPES).map(type => [type, Card]))
