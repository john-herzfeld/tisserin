import { Handle, NodeResizer, Position, useUpdateNodeInternals } from "@xyflow/react"
import { createContext, useContext, useEffect, useRef } from "react"
import { CronField, DateField, FailureField, LongText, TextInput, useDraft } from "./fields.jsx"
import { ActionSettings, AddPair, CollectField, CONDITIONS, DELAYS, EachField, formatOf, IfField, LeadField, limitOf, OperationField, OPERATIONS, RemovePair, shownIn, SocketField, SocketFields, TextField } from "./gates.jsx"
import { LogsField, logsName, MetricField, metricName, metricSummary } from "./grafana.jsx"
import { actionOf, ANY, appName, appOf, calledOf, choicesFor, FAMILIES, familyOf, fieldName, firstOutput, GRAFANA, groupOf, inputsOf, isData, isDoor, isQuery, isRole, NOTE, pairsOf, outputKind, outputsOf, TYPES } from "./graph.js"
import { baseName, every, QueryField, RowsField } from "./database.jsx"
import { Icon, iconOf } from "./icons.jsx"
import { HttpField, HttpSockets } from "./http.jsx"
import { KafkaField } from "./kafka.jsx"
import { KindField, Picker } from "./pick.jsx"
import { PreviewField } from "./preview.jsx"
import { NodeProgress, STEPS } from "./progress.jsx"
import { parseCron } from "./schedule.js"
import { keysOf, read } from "./schema.js"
import { t } from "./settings.js"
import { SharedField } from "./shared.jsx"
import { Sheet, useTouch } from "./touch.jsx"

export const Editor = createContext(null)

export function Socket({ type, name, kind, label, style, children }) {
  return (
    <div className={`socket-row ${type === "source" ? "justify-end" : ""}`} style={style}
      onClick={event => event.target.closest(".react-flow__handle") && event.stopPropagation()}>{/* linking is not selecting */}
      {label && <span className="socket-label" title={label}>{label}</span>}
      {children}
      <Handle type={type} id={name || undefined} position={type === "source" ? Position.Right : Position.Left} className={`socket-${kind}`} />
    </div>
  )
}

function Field({ id, type, data }) {
  const role = familyOf(type)
  return <>{isRole(role) && <KindField id={id} type={type} value={data.value} role={role} />}{type !== role && <Settings id={id} type={type} data={data} />}</>
}

/** Starts what follows, at each click. */
function PushButton({ id, off }) {
  const { launch, busy } = useContext(Editor)
  return <button className="btn btn-primary btn-sm w-full nodrag" disabled={busy || off} onClick={() => launch(id)}>{t("Trigger")}</button>
}

function Settings({ id, type, data }) {
  const { setValue, setData, own, monitoring } = useContext(Editor)
  const { value } = data
  const typed = { value, onChange: text => setValue(id, text), "aria-label": TYPES[type].label }
  switch (type) {
    case "cron": return <CronField {...typed} />
    case "date": return <DateField {...typed} />
    case "prompt":
    case "schema": return <SharedField id={id} kind={type} data={data} />
    case "text": return <LongText {...typed} title={t("Text")} />
    case "integer": return <TextInput {...typed} type="number" step="1" className="input input-sm w-full nodrag" />
    case "button": return <PushButton id={id} off={data.off} />
    case "json": return <LongText {...typed} title="JSON" className="font-mono" spellCheck="false" />
    case "http": return <HttpField id={id} data={data} />
    case "kafka": return <KafkaField id={id} data={data} />
    case "dbrows": return <RowsField id={id} data={data} />
    case "dbread":
    case "dbwrite": return <QueryField id={id} type={type} data={data} />
    case "logs": return <LogsField id={id} data={data} />
    case "metric": return <MetricField id={id} value={value} />
    case "if": return <IfField id={id} data={data} />
    case "foreach": return <EachField id={id} value={value} />
    case "collect": return <CollectField id={id} data={data} />
    case "math":
    case "keyvalue": return <OperationField id={id} type={type} value={value} />
    case "split":
    case "strip":
    case "replace":
    case "contains":
    case "length":
    case "count": return <TextField id={id} type={type} value={value} />
    case "bool":
    case "tojson": return null
    case "preview": return <PreviewField id={id} />
    case "union": return <label className="label text-xs whitespace-normal nodrag">
      <input type="checkbox" className="checkbox checkbox-xs" checked={data.wait} onChange={event => setData(id, { wait: event.target.checked })} />
      {t("Wait")}
    </label>
    case "event": return <><Picker id={id} type={type} value={value} />{value && <LeadField id={id} params={data.params} />}</>
    case "failure": return <FailureField {...typed} own={own} workflows={monitoring.workflows} />
    case "alert": return <Picker id={id} type={type} value={value} />
    case "action": return <ActionSettings id={id} name={value} params={data.params} />
    case "note": return <LongText {...typed} title={t("Note")} />
    case "linked": return <Held nodes={groupOf(value)?.graph.nodes} missing={t("This group no longer exists.")} />
    case "call": return <Held nodes={calledOf(value)?.nodes} missing={t("This workflow can no longer be called.")} />
    default: return null
  }
}

/** The name of a socket of the group, next to it. */
function DoorName({ id, type, value }) {
  const { setValue } = useContext(Editor)
  return <TextInput value={value} onChange={text => setValue(id, text)} maxLength="60" aria-label={t("Name")} placeholder={TYPES[type].label} className="input input-sm flex-1 min-w-0 nodrag" />
}

/** What a group or a called workflow holds, at a glance. */
function Held({ nodes, missing }) {
  const editor = useContext(Editor)
  if (!nodes) return <p className="text-error text-sm">{missing}</p>
  return <p className="node-held">{nodes.filter(n => n.type !== "note" && !isDoor(n.type)).map(({ type, value = "" }, id) => {
    const name = titleOf(type, value, editor)
    return <span key={id} role="img" aria-label={name} title={name} style={{ color: FAMILIES[familyOf(type)].color }}><Icon name={iconOf(type, value)} /></span>
  })}</p>
}

const RHYTHMS = { days: t("Every day"), week: t("Every week"), month: t("Every month"), hours: t("Every hour") }
function rhythm(value) {
  const { mode, step = 1 } = parseCron(value)
  return mode === "custom" ? "Cron" : mode === "minutes" ? t("Every {time}", { time: `${step} min` }) : step === 1 ? RHYTHMS[mode]
    : t("Every {time}", { time: mode === "hours" ? `${step} h` : t("{n} d", { n: step }) })
}
/** [the name a node has in the add menu, what was chosen in it] */
function nameOf(type, value, { agents, actions, monitoring }) {
  const app = (list, item = list.find(i => i.name === value)) => item ? appOf(value) === GRAFANA || item.form ? item.label : `${appName(appOf(value))}, ${item.label}` : value
  const listed = () => choicesFor(type, monitoring).find(c => c.value === value)?.title ?? value
  const chosen = { failure: () => t("Workflow"), cron: () => rhythm(value), date: () => t("On a date"), button: () => t("Button"), http: () => "HTTP", signal: () => value, action: () => app(actions), agent: () => agents.find(a => a.slug === value)?.name ?? value,
    alert: () => [t("Alert"), listed()], event: () => [t("Event"), listed()], kafka: () => ["Kafka", value], logs: () => ["Logs", logsName(value)], metric: () => [t("Metric"), metricName(value)], linked: () => groupOf(value)?.name ?? t("Removed"), call: () => calledOf(value)?.name ?? t("Removed"),
    dbrows: () => [baseName(value), t("New rows")], dbread: () => [baseName(value), t("Read")], dbwrite: () => [baseName(value), t("Write")],
    math: () => OPERATIONS.math.find(([key]) => key === value)?.[1], keyvalue: () => OPERATIONS.keyvalue.find(([key]) => key === value)?.[1] }[type]?.()
  const node = FAMILIES[isRole(familyOf(type)) ? familyOf(type) : ""]?.label ?? TYPES[type].label
  const name = Array.isArray(chosen) ? chosen.filter(Boolean).join(", ") : chosen
  return [node, name || ""]
}
const titleOf = (...node) => { const [role, name] = nameOf(...node); return name ? t("{node}: {name}", { node: role, name }) : role }

const two = number => String(number).padStart(2, "0")
/** The setting of a node in a line, when its fields are in the sheet. */
function summary(type, { value, params }, editor) {
  if (type === "cron") {
    const { mode, step, hour, minute } = parseCron(value)
    return mode === "custom" ? value : mode === "minutes" ? `${step} min` : mode === "hours" ? `${step} h`
      : `${{ days: step === 1 ? t("Every day") : t("{n} d", { n: step }), week: t("Week"), month: t("Month") }[mode]}, ${two(hour)}:${two(minute)}`
  }
  if (type === "action") return (actionOf(value)?.form?.map(f => shownIn(f, params[f.name])) ?? Object.values(params)).filter(Boolean).join(" · ")
  if (type === "dbrows") return [params.table, every(params.minutes)].filter(Boolean).join(", ")
  if (isQuery(type)) return params.sql ?? ""
  if (type === "event") return choicesFor(type, editor.monitoring).find(c => c.value === value)?.note ?? ""
  if (type === "date") return value.replace("T", " ")
  if (type === "failure") return value === ANY ? t("Any workflow") : editor.monitoring.workflows.find(w => String(w.id) === value)?.name ?? t("Removed")
  if (type === "http") return [value, params.url].filter(Boolean).join(" ")
  if (type === "foreach") return limitOf(value)
  if (type === "collect") return DELAYS.find(([key]) => key === value)?.[1] ?? `${value} min`
  if (type === "if") return [params.field && fieldName(params.field), CONDITIONS.find(([key]) => key === value)?.[1], params.value].filter(Boolean).join(" ")
  if (type === "math") return params.value ?? ""
  if (type === "kafka") return Object.keys(params).map(fieldName).join(", ")
  if (type === "keyvalue") return params.key ?? ""
  if (type === "tojson") return pairsOf(value).map(n => params["key" + n]).filter(Boolean).join(", ")
  if (TYPES[type].family === "text") return [params.separator ?? params.characters ?? params.find, params.with ?? (value === "number" ? params.number : "")].filter(Boolean).join(" → ")
  if (type === "metric") return metricSummary(value)
  if (type === "prompt" && params.prompt) return params.prompt
  if (type === "schema") return params.schema ?? keysOf(read(value) ?? {}).map(([key]) => key).join(", ")
  if (type === "linked") return groupOf(value)?.graph.nodes.filter(n => !["note", "input", "output"].includes(n.type)).map(n => titleOf(n.type, n.value ?? "", editor)).join(" → ") ?? ""
  return ["prompt", "text", "integer", "json"].includes(type) || isDoor(type) ? value : ""
}

function launchable(id, type, { value, off, params }, editor) {
  if (off || editor.inGroup) return false
  return ["cron", "date", "failure", "in"].includes(type) || type === "kafka" && value !== "" || type === "dbrows" && !!params?.table || isData(type) && !editor.inputs.has(id)
    || type === "signal" && editor.signals.some(s => s.name === value) || ["alert", "event"].includes(type) && choicesFor(type, editor.monitoring).some(c => c.value === value)
}

const Tool = ({ icon, label, ...rest }) => <button className="btn btn-ghost btn-square btn-sm" aria-label={label} title={label} {...rest}><Icon name={icon} /></button>

const SheetRow = ({ label, children }) => <div className="flex items-center gap-1">{label && <span className="w-24 shrink-0">{label}</span>}{children}</div>

/** With a finger: all that can be done with the selected node. */
export function NodeSheet({ node: { id, type, data }, close, duplicate }) {
  const editor = useContext(Editor)
  const step = editor.steps[id]?.step
  return (
    <Sheet title={titleOf(type, data.value, editor)} color={FAMILIES[familyOf(type)].color} close={close} tools={<>
      {launchable(id, type, data, editor) && <Tool icon="run" label={t("Run")} disabled={editor.busy} onClick={() => editor.launch(id, editor.leaves(id, type, data.value))} />}
      {step?.url && <a className="btn btn-ghost btn-square btn-sm" href={step.url} target="_blank" rel="noreferrer" aria-label={t("Open")}><Icon name="open" /></a>}
      {type === "linked" && <><Tool icon="pen" label={t("Edit the group")} onClick={() => editor.openGroup(data.value)} /><Tool icon="unlink" label={t("Unlink: keep a copy")} onClick={() => editor.unlink(id)} /></>}
      {type === "call" && calledOf(data.value) && <Tool icon="pen" label={t("Open the workflow")} onClick={() => editor.openWorkflow(data.value)} />}
      {type !== "note" && <Tool icon="power" label={data.off ? t("Turn on") : t("Turn off")} onClick={() => editor.setData(id, { off: !data.off })} />}
      <Tool icon="duplicate" label={t("Duplicate")} onClick={duplicate} />
      <Tool icon="trash" label={t("Delete")} onClick={() => editor.remove(id)} />
    </>}>
      {!data.off && editor.steps[id]?.retrying && <p className="text-warning whitespace-pre-wrap break-words">{t("Trying again: {error}", { error: editor.steps[id].retrying })}</p>}
      {!data.off && editor.steps[id]?.error && <p className="text-error whitespace-pre-wrap break-words">{editor.steps[id].error}</p>}
      {isDoor(type) ? <DoorName id={id} type={type} value={data.value} /> : <Field key={id} id={id} type={type} data={data} />}
      {(["action", "if", "math", "keyvalue", "tojson", "dbread", "dbwrite"].includes(type) || TYPES[type].family === "text") && <SocketFields key={`${id}-sockets`} id={id} type={type} data={data} />}
      {type === "http" && <HttpSockets id={id} data={data} entries={inputsOf({ type, data })} fields Row={SheetRow} />}
      {editor.errors.filter(e => e.node === id).map(e => <p key={e.text} className="text-error">{e.text}</p>)}
    </Sheet>
  )
}

function Card({ id, type, data, selected }) {
  const editor = useContext(Editor)
  const touch = useTouch()
  const { errors, steps, inputs, launch, remove, setData, busy } = editor
  const problems = errors.filter(e => e.node === id)
  const progress = !data.off && steps[id], step = progress?.step
  const hasInput = inputs.has(id)
  const entries = inputsOf({ type, data })
  const { collapsed, value, off } = data
  const family = familyOf(type), door = isDoor(type), isNamed = ["linked", "call"].includes(type) // by what it links
  const isStatic = isData(type) && !hasInput
  const outputs = Object.keys(outputsOf(type, value))
  const isSignal = ["signal", "alert", "kafka", "dbrows", "failure"].includes(type)
  const canLaunch = launchable(id, type, data, editor)
  const sentBy = output => isStatic ? "data" : type === "button" ? "trigger" : type === "linked" ? outputKind({ id, type, data }, [], output) : "data-trigger"
  const updateInternals = useUpdateNodeInternals()
  const shape = `${collapsed} ${outputs.join()} ${Object.keys(entries).map(name => name + inputs.has(`${id}@${name}`)).join()}`
  useEffect(() => updateInternals(id), [id, shape, updateInternals])

  const name = titleOf(type, value, editor), [role, chosen] = nameOf(type, value, editor), use = type.startsWith("db") ? TYPES[type].label : "" // of a database
  const place = (index, count) => ({ position: "absolute", insetInline: 0, top: `${(index + 1) * 100 / (count + 1)}%`, height: 0, padding: 0, minHeight: 0 })
  return (
    <div data-node={id} style={{ "--family": FAMILIES[family].color }}
      className={`planner-node ${["prompt", "text", "json", "signal"].includes(type) ? "is-wide" : type === "http" ? "is-wide has-fields" : type === "schema" ? "is-schema" : ["action", "dbread", "dbwrite"].includes(type) ? "has-fields" : family === "text" ? "is-text" : ""} ${problems.length ? "is-wrong" : ""} ${selected ? "is-selected" : ""} ${off ? "is-off" : ""}`}>
      <div className={`node-header ${collapsed ? "rounded-b-md" : ""}`} onDoubleClick={() => touch || setData(id, { collapsed: !collapsed })}>
        {!touch && <button className="node-button nodrag" aria-label={collapsed ? t("Expand this node") : t("Collapse this node")} aria-expanded={!collapsed}
          onClick={() => setData(id, { collapsed: !collapsed })}>{collapsed ? "▸" : "▾"}</button>}
        <Icon name={iconOf(type, value)} className="size-3.5 shrink-0 node-glyph" />
        <span className="truncate flex-1" title={name}>{use ? baseName(value) : (isRole(family) || isNamed) && chosen || role}{!isRole(family) && !isNamed && chosen && <span className="node-chosen">{chosen}</span>}{use && <span className="node-chosen">{use}</span>}</span>
        {step && !step.off && <a className={`badge badge-xs ${STEPS[step.status][1]}`} title={step.error || t("Last run")}
          href={step.url || undefined} target="_blank" rel="noreferrer">{STEPS[step.status][0]}</a>}
        {canLaunch && !touch && <button className="node-button nodrag" disabled={busy} onClick={() => launch(id, editor.leaves(id, type, data.value))} aria-label={t("Run")}
          title={isSignal ? t("Replay the last one") : t("Run")}><Icon name="run" className="size-3.5" /></button>}
        {type === "linked" && !touch && <>
          <button className="node-button nodrag" aria-label={t("Edit the group")} title={t("Edit the group")} disabled={!groupOf(value)} onClick={() => editor.openGroup(value)}><Icon name="pen" className="size-3.5" /></button>
          <button className="node-button nodrag" aria-label={t("Unlink: keep a copy")} title={t("Unlink: keep a copy")} disabled={!groupOf(value)} onClick={() => editor.unlink(id)}><Icon name="unlink" className="size-3.5" /></button></>}
        {type === "call" && !touch && <button className="node-button nodrag" aria-label={t("Open the workflow")} title={t("Open the workflow")} disabled={!calledOf(value)} onClick={() => editor.openWorkflow(value)}><Icon name="pen" className="size-3.5" /></button>}
        {!touch && <button className="node-button nodrag" aria-label={off ? t("Turn on") : t("Turn off")} title={off ? t("Turn on") : t("Turn off")} onClick={() => setData(id, { off: !off })}><Icon name="power" className="size-3.5" /></button>}
        {!touch && <button className="node-button nodrag" aria-label={t("Delete this node")} title={t("Delete this node")} onClick={() => remove(id)}><Icon name="trash" className="size-3.5" /></button>}
        {collapsed && <>
          {outputs.map((output, i) => <Socket key={output} type="source" name={output} kind={sentBy(output)} style={place(i, outputs.length)} />)}
          {Object.entries(entries).map(([input, [, kind]], i, every) =>
            <Socket key={input} type="target" name={input} kind={kind} style={place(i, every.length)} />)}
        </>}
      </div>
      {!collapsed && <div className="py-1.5 space-y-1">
        {outputs.map(output => <Socket key={output} type="source" name={output} kind={sentBy(output)}
          label={outputsOf(type, value)[output] ?? { agent: t("Answer"), http: t("Answer"), action: actionOf(value)?.passes ? t("Text") : t("Result"), math: t("Result"), bool: "1 / 0", integer: t("Number"), text: t("Text"), button: t("Trigger"), cron: t("Time"), date: t("Time"), kafka: t("Message"), tojson: "JSON", foreach: t("Item"), collect: formatOf(data) === "json" ? t("List") : t("Text"), split: value === "all" ? t("Pieces") : t("Piece"), strip: t("Text"), replace: t("Text"), contains: "true / false", length: t("Number"), count: t("Number"), logs: data.params.count ? t("Count") : t("Lines"), dbrows: t("Rows"), dbread: t("Rows"), dbwrite: t("Result"), metric: t("Values"), input: "", in: "" }[type] ?? t("Data")}>{door && <DoorName id={id} type={type} value={value} />}</Socket>)}
        {door ? null : touch && !["preview", "button"].includes(type) ? <p className="px-3.5 truncate opacity-70">{summary(type, data, editor)}</p>
          : <div className="px-3 space-y-1"><Field id={id} type={type} data={data} /></div>}
        {type === "http" ? <HttpSockets id={id} data={data} entries={entries} fields={!touch} /> : Object.entries(entries).map(([input, [title, kind]]) => <Socket key={input} type="target" name={input} kind={kind} label={door ? "" : title}>{door && <DoorName id={id} type={type} value={value} />}
          {!touch && <SocketField id={id} name={input} label={title} params={data.params} action={value} />}
          {!touch && type === "tojson" && <RemovePair id={id} name={input} data={data} />}</Socket>)}
        {!touch && type === "tojson" && <div className="px-3"><AddPair id={id} value={value} /></div>}
      </div>}
      {!collapsed && progress?.total > 1 && !step.off && <NodeProgress of={progress} />}
      {problems.map(e => <p key={e.text} className="px-3 pb-1.5 text-xs text-error">{e.text}</p>)}
      {progress?.retrying && <p className="node-error is-retrying nodrag nowheel" title={progress.retrying}>{t("Trying again: {error}", { error: progress.retrying })}</p>}
      {progress?.error && !problems.length && <p className="node-error nodrag nowheel" title={progress.error}>{progress.error}</p>}
    </div>
  )
}

/** A text on the graph, or a frame around some nodes: it has no cable, and changes nothing to a run. */
function Note({ id, data: { value }, selected }) {
  const { setValue, remove } = useContext(Editor)
  const touch = useTouch(), field = useRef(null), [draft, change] = useDraft(value, text => setValue(id, text)), editing = selected && !touch
  useEffect(() => { if (editing && !value) field.current?.focus() }, [editing])
  const [title, ...lines] = value.split("\n"), hasTitle = lines.some(line => line.trim())
  return <div data-node={id} className={`note ${selected ? "is-selected" : ""}`}>
    <NodeResizer isVisible={editing} minWidth={NOTE.width / 2} minHeight={NOTE.height / 2} />
    {editing ? <><textarea ref={field} className="nodrag nowheel" aria-label={t("Note")} placeholder={t("Note")} value={draft} onChange={event => change(event.target.value)} />
      <button className="node-button nodrag" aria-label={t("Delete this node")} title={t("Delete this node")} onClick={() => remove(id)}><Icon name="trash" className="size-3.5" /></button></>
      : value ? <p>{hasTitle && <b>{title}</b>}{hasTitle ? lines.join("\n") : value}</p> : <p className="opacity-60">{t("Note")}</p>}
  </div>
}

export const nodeTypes = { ...Object.fromEntries(Object.keys(TYPES).map(type => [type, Card])), note: Note }
