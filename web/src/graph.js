// Between what is saved (graph, which the engine runs, and layout, for the editor) and React Flow. The server checks everything again (graph.py): these rules only avoid mistakes.

import { when } from "./api.js"
import { morning } from "./schedule.js"
import { settings, t } from "./settings.js"

export const FAMILIES = {
  trigger: { label: t("Trigger"), color: "var(--family-trigger)" },
  source: { label: t("Source"), color: "var(--family-source)" },
  actionable: { label: t("Actionable"), color: "var(--family-actionable)" },
  write: { label: t("Write"), color: "var(--family-write)" },
  flow: { label: t("Flow"), color: "var(--family-flow)" },
  values: { label: t("Values"), color: "var(--family-values)" },
  text: { label: t("Text"), color: "var(--family-text)" },
  group: { label: t("Group"), color: "var(--family-group)" },
  called: { label: t("Workflow"), color: "var(--family-group)" },
}
/** Their nodes are chosen in the node itself: what a user declares goes there. */
export const isRole = family => ["trigger", "source", "actionable"].includes(family)

export const CABLES = {
  "data-trigger": t("Data trigger"),
  trigger: t("Trigger"),
  data: t("Data"),
}

// inputs: { saved name: [label, kind of cable] }.
const TRIGGERED = { "": [t("Trigger"), "trigger"] }
const TEXT = { "": [t("Text"), "data-trigger"] }, FIND = [t("Find"), "data"]
const ACTIVATED = { "": [t("Input"), "data-trigger"] }
export const TYPES = {
  // Just added: they become one of the others.
  trigger: { label: t("Trigger"), family: "trigger", inputs: {} },
  source: { label: t("Source"), family: "source", inputs: TRIGGERED },
  actionable: { label: t("Actionable"), family: "actionable", inputs: ACTIVATED },
  signal: { label: t("Signal"), family: "trigger", inputs: {} },
  cron: { label: "Cron", family: "trigger", inputs: {} },
  date: { label: t("Date"), family: "trigger", inputs: {} },
  button: { label: t("Button"), family: "trigger", inputs: {} },
  event: { label: t("Event"), family: "trigger", inputs: {} },
  failure: { label: t("Workflow"), family: "trigger", inputs: {} },
  agent: { label: t("Agent"), family: "actionable", inputs: ACTIVATED },
  action: { label: t("Action"), family: "actionable", inputs: ACTIVATED },
  http: { label: "HTTP", family: "actionable", inputs: {} },
  alert: { label: t("Alert"), family: "trigger", inputs: {} },
  kafka: { label: "Kafka", family: "trigger", inputs: {} },
  dbrows: { label: t("New rows"), family: "trigger", inputs: {} },
  dbread: { label: t("Read"), family: "source", inputs: TRIGGERED },
  dbwrite: { label: t("Write"), family: "actionable", inputs: ACTIVATED },
  logs: { label: "Logs", family: "source", inputs: TRIGGERED },
  metric: { label: t("Metric"), family: "source", inputs: TRIGGERED },
  prompt: { label: "Prompt", family: "write", inputs: TRIGGERED },
  text: { label: t("Text"), family: "write", inputs: TRIGGERED },
  integer: { label: t("Integer"), family: "values", inputs: TRIGGERED },
  json: { label: "JSON", family: "write", inputs: TRIGGERED },
  schema: { label: t("Schema"), family: "write", inputs: TRIGGERED },
  note: { label: t("Note"), family: "write", inputs: {} },
  linked: { label: t("Group"), family: "group", inputs: {} },
  input: { label: t("Input"), family: "group", inputs: {} },
  output: { label: t("Output"), family: "group", inputs: { "": [t("Data"), "data-trigger"] } },
  in: { label: t("In"), family: "called", inputs: {} },
  out: { label: t("Out"), family: "called", inputs: { "": [t("Data"), "data-trigger"] } },
  call: { label: t("Workflow"), family: "called", inputs: ACTIVATED },
  union: { label: t("Union"), family: "flow", inputs: { trigger: [t("Trigger"), "data-trigger"], aggregate: [t("Data"), "data"] } },
  if: { label: t("If"), family: "flow", inputs: { "": [t("Data"), "data-trigger"], value: [t("Value"), "data"] } },
  foreach: { label: t("For Each"), family: "flow", inputs: { "": [t("List"), "data-trigger"] } },
  collect: { label: t("Collect"), family: "flow", inputs: { "": [t("Item"), "data-trigger"] } },
  math: { label: t("Math"), family: "values", inputs: { "": ["A", "data-trigger"], value: ["B", "data"] } },
  bool: { label: "Bool", family: "values", inputs: { "": [t("Trigger"), "trigger"], value: [t("Data"), "data"] } },
  keyvalue: { label: t("Key Value"), family: "values", inputs: { "": ["JSON", "data-trigger"], key: [t("Key"), "data"] } },
  preview: { label: t("Preview"), family: "flow", inputs: { "": [t("Data"), "data-trigger"] } },
  tojson: { label: t("To JSON"), family: "values", inputs: { key1: [t("Key"), "data"], value1: [t("Value"), "data-trigger"] } },
  split: { label: t("Split"), family: "text", inputs: { ...TEXT, separator: [t("Separator"), "data"] } },
  strip: { label: t("Strip"), family: "text", inputs: { ...TEXT, characters: [t("Characters"), "data"] } },
  replace: { label: t("Replace"), family: "text", inputs: { ...TEXT, find: FIND, with: [t("With"), "data"] } },
  contains: { label: t("Contains"), family: "text", inputs: { ...TEXT, find: FIND } },
  length: { label: t("Length"), family: "text", inputs: TEXT },
  count: { label: t("Count"), family: "text", inputs: { ...TEXT, find: FIND } },
}

/** The conditions that compare with nothing. */
export const ALONE = ["empty", "empty-not", "number", "digits", "letters", "alphanumeric", "ascii", "json"]
export const pairsOf = value => value.split(",").filter(Boolean)
/** A field that is typed, or brought by a cable; the others are chosen. */
export const isTyped = field => ["text", "datetime"].includes(field.type)
/** user_login -> User login */
export const fieldName = name => name === "text" ? t("Text") : name.replaceAll("_", " ").replace(/^./, c => c.toUpperCase())
export const SET = "set."
export const actionOf = value => settings.actions.find(a => a.name === value)
export const groupOf = value => settings.groups.find(g => String(g.id) === value)
/** A workflow that others can call: { id, name, ready, workflows, nodes, start, inputs, outputs }. */
export const calledOf = value => settings.calls.find(c => String(c.id) === value)
/** The nodes with a single field: the name of a socket. */
export const isDoor = type => ["input", "output", "in", "out"].includes(type)
const OUT = "out."
/** The sockets of a linked group: { id: label }, from top to bottom. */
const socketsOf = (type, group) => Object.fromEntries((group?.graph.nodes ?? []).filter(n => n.type === type)
  .sort((a, b) => (group.layout?.[a.id]?.y ?? 0) - (group.layout?.[b.id]?.y ?? 0)).map(n => [n.id, n.value || TYPES[type].label]))
/** Where a socket of a linked group leads: [node of the group, its socket]. */
const behind = (group, door) => group.graph.edges.filter(e => e.source === door).map(e => [group.graph.nodes.find(n => n.id === e.target), e.input ?? ""]).filter(([node]) => node)
  .map(([node, input]) => [{ type: node.type, data: { value: node.value ?? "", params: node.params ?? {} } }, input])
function kindBehind(group, door) {
  const kinds = behind(group, door).map(([node, input]) => inputsOf(node)[input]?.[1] ?? "data-trigger")
  return !kinds.length || kinds.includes("data-trigger") ? "data-trigger" : kinds.includes("trigger") ? "trigger" : "data"
}
export const isQuery = type => ["dbread", "dbwrite"].includes(type)
const SQL = /'[^']*'|"[^"]*"|`[^`]*`|--[^\n]*|\/\*[^]*?\*\/|::|(?<![A-Za-z0-9_:]):([A-Za-z_][A-Za-z0-9_]{0,39})/g
/** The :names of a query, each once, as the server finds them (texts.py). */
export const placeholders = (sql = "") => [...new Set([...sql.matchAll(SQL)].map(m => m[1]).filter(Boolean))]
export const HOLE = "name."
export const METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
/** The numbers of the headers of a request. */
export const headersOf = (params = {}) => Object.keys(params).map(name => /^header(\d{1,4})$/.exec(name)?.[1]).filter(Boolean).sort((a, b) => a - b)
/** The {{names}} of a request, each once, as the server finds them (texts.py). Tisserin knows {{id}}. linked: the fields a cable replaces. */
export function holesOf({ value: method, params = {} }, linked = () => false) {
  const written = ["url", ...headersOf(params).map(n => "value" + n), ...method === "GET" ? [] : ["body"]].filter(name => !linked(name)).map(name => params[name] ?? "")
  return [...new Set(written.flatMap(text => [...text.matchAll(/\{\{\s*([\p{L}\p{N}_.-]+)\s*(?:=[^{}]*)?\}\}/gu)].map(m => m[1])))].filter(name => name !== "id")
}
/** The sockets on the left of a node: those of its type, or those of its settings. */
export function inputsOf({ type, data }) {
  if (type === "keyvalue" && data?.value === "set") return { ...TYPES.keyvalue.inputs, value: [t("Value"), "data"] }
  if (type === "collect" && data?.value === "trigger") return { ...TYPES.collect.inputs, now: [t("Collect now"), "trigger"] }
  if (type === "split" && data?.value === "number") return { ...TYPES.split.inputs, number: [t("Number"), "data"] }
  if (type === "if" && ALONE.includes(data?.value)) return { "": TYPES.if.inputs[""] }
  if (type === "math" && data?.value === "round") return { "": TYPES.math.inputs[""], value: [t("Decimals"), "data"] }
  if (type === "tojson" && data) return Object.fromEntries(pairsOf(data.value).flatMap(n => [["key" + n, [t("Key"), "data"]], ["value" + n, [t("Value"), "data-trigger"]]]))
  if (type === "action") {
    const { form, fields = [] } = actionOf(data?.value) ?? {}
    return { "": form ? [t("Text"), "data-trigger"] : ACTIVATED[""],
      ...Object.fromEntries((form?.filter(isTyped) ?? fields.map(name => ({ name, label: fieldName(name) }))).map(f => [SET + f.name, [f.label, "data"]])) }
  }
  if (isQuery(type)) return { ...TYPES[type].inputs, ...Object.fromEntries(placeholders(data?.params?.sql).map(name => [SET + name, [name, "data"]])) }
  if (type === "http") {
    const { value: method, params } = data ?? { value: "GET", params: {} }, any = "data-trigger"
    return { "": TRIGGERED[""], url: [t("Address"), any], ...Object.fromEntries(headersOf(params).map(n => ["value" + n, [params["header" + n] || t("Header"), any]])),
      ...method !== "GET" && { body: [t("Body"), any] }, ...Object.fromEntries(holesOf({ value: method, params }).map(name => [HOLE + name, [fieldName(name), any]])), read: [t("Keep"), any] }
  }
  if (type === "call") {
    const { start, inputs = [] } = calledOf(data?.value) ?? {}
    return { "": [start || t("In"), "data-trigger"], ...Object.fromEntries(inputs.map(i => [SET + i.id, [i.name || t("In"), "data"]])) }
  }
  if (type === "linked") {
    const group = groupOf(data?.value)
    return Object.fromEntries(Object.entries(socketsOf("input", group)).map(([id, label]) => [id, [label, kindBehind(group, id)]]))
  }
  return TYPES[type].inputs
}
/** A socket that takes one cable, or else what is typed in it. */
export const isSetting = handle => !["", "trigger", "aggregate", "now"].includes(handle ?? "")
const isSingle = ({ type, data }, handle) => type === "linked" ? !!groupOf(data.value) && behind(groupOf(data.value), handle).some(([, input]) => isSetting(input)) : isSetting(handle)

export const GRAFANA = "grafana"
/** The signal of the Alert trigger, which has its own choice in the menu. */
const ALERT = "grafana.alert"
export const FOLDER = "folder:"
export const outputsOf = (type, value) => ({ note: {}, output: {}, out: {}, call: type === "call" ? { ...Object.fromEntries((calledOf(value)?.outputs ?? []).map(o => [OUT + o.id, o.name || t("Out")])), failed: t("Failed") } : null, linked: type === "linked" ? socketsOf("output", groupOf(value)) : null, alert: { firing: t("Start"), resolved: t("End") }, event: { start: t("Start"), end: t("End") }, failure: { ...value !== ANY && { finished: t("Finished"), succeeded: t("Succeeded") }, failed: t("Failed"), recovered: t("Works again") }, if: { true: t("True"), false: t("False") } })[type] ?? { "": null }
export const firstOutput = (type, value) => Object.keys(outputsOf(type, value))[0]
export const isData = type => ["prompt", "text", "integer", "json", "schema", "logs", "metric", "dbread"].includes(type)
export const appOf = name => name.split(".")[0]
export const appName = app => settings.actions.find(item => item.app === app)?.appLabel ?? app.charAt(0).toUpperCase() + app.slice(1)
export const familyOf = type => TYPES[type].family

const CATEGORY = "category:"
const EVENT_FIELDS = ["title", "category", "place", "start", "end", "calendar", "guests", "url", "description"]
const FAILURE_FIELDS = ["workflow", "status", "step", "error", "url", "run"]
export const ANY = "any" // workflow
/** The next time among events; "" when all are past. */
const nextOf = events => { const at = events.map(e => e.at).filter(at => new Date(at) > Date.now()).sort((a, b) => new Date(a) - new Date(b))[0]; return at ? when(at) : "" }
function eventsOf(events) {
  const calendars = settings.calendars.filter(c => events.some(e => e.calendar === c.slug))
  return [...events.map(e => ({ value: e.value, title: e.title, detail: calendars.find(c => c.slug === e.calendar)?.name, note: nextOf([e]) })),
    ...calendars.flatMap(({ slug, name }) => {
      const mine = events.filter(e => e.calendar === slug)
      return [...[...new Set(mine.flatMap(e => e.categories))].sort().map(category => ({ value: `${slug}/${CATEGORY}${category}`,
        title: t("All: {folder}", { folder: category }), detail: name, note: nextOf(mine.filter(e => e.categories.includes(category))) })),
      { value: slug, title: t("All: {folder}", { folder: name }), detail: name, note: nextOf(mine) }]
    })]
}

/** The alerts or the events that can be chosen: [{ value, title, detail, hint, note, count }]. */
export function choicesFor(type, { rules, events }) {
  if (type === "event") return eventsOf(events)
  if (type === "alert") {
    const folders = [...new Set(rules.map(r => r.folder))]
    return [...rules.map(r => ({ value: r.name, title: r.title, detail: r.folder, hint: [r.help, ...r.firing].filter(Boolean).join("\n"), count: r.count }))
      .sort((a, b) => (b.count > 0) - (a.count > 0) || a.title.localeCompare(b.title, settings.lang)),
      ...folders.map(folder => ({ value: FOLDER + folder, title: t("All: {folder}", { folder }), detail: folder,
        count: rules.filter(r => r.folder === folder).reduce((sum, r) => sum + r.count, 0) }))]
  }
  return []
}

/** The {{…}} brought by what starts the workflow. alert: a label of an alert. */
export function variables(nodes, signals, rules) {
  const found = nodes.flatMap(({ type, value, params }) => {
    if (type === "signal") return (signals.find(s => s.name === value)?.fields ?? []).map(name => ({ name }))
    if (type === "kafka") return Object.keys(params).filter(name => name !== "text").map(name => ({ name }))
    if (type === "event") return EVENT_FIELDS.map(name => ({ name }))
    if (type === "failure") return FAILURE_FIELDS.map(name => ({ name }))
    if (type !== "alert") return []
    const labels = rules.filter(r => r.name === value || FOLDER + r.folder === value).flatMap(r => r.labels)
    return [...labels, "severity", "title", "folder"].map(name => ({ name, alert: true }))
  })
  return [...new Map(found.map(field => [field.name, field])).values()]
}

const madeBy = ({ app, name }) => app === "tisserin" ? "Tisserin" : app === GRAFANA ? "Grafana" : t("Your apps")
/** What was declared says which application it is of; a plug-in has its own title. */
const withApp = item => item.form ? item : { ...item, label: `${appName(item.app)} · ${item.label}` }
/** What a Trigger, a Source or an Actionable can be: [{ value, type, start, title, detail }]. start: the first value of the node; detail: the group. */
export function kindsOf(role, { agents, signals, actions }) {
  const kind = (type, title, detail, start = "") => ({ value: type, type, start, title, detail })
  const bases = (type, list) => list.map(({ slug, name }) => ({ value: `${type}:${slug}`, type, start: slug, title: name, detail: t("Database") }))
  const named = (type, list, group) => list.map(item => ({ value: `${type}:${item.name ?? item.slug}`, type, start: item.name ?? item.slug, title: item.label ?? item.name, detail: group(item), hint: item.topic }))
  const found = {
    trigger: () => [kind("cron", t("Every day, week…"), t("Time"), "0 9 * * *"), kind("date", t("On a date"), t("Time"), morning({ in: 1 })), kind("button", t("Button"), t("By hand")),
      kind("failure", t("Workflow"), "Tisserin", ANY),
      ...settings.calendars.length ? [kind("event", t("Calendar event"), t("Time"))] : [],
      ...settings.alerts ? [kind("alert", t("Alert"), "Grafana")] : [], ...settings.kafka ? [kind("kafka", t("Message of a topic"), "Kafka")] : [],
      ...settings.databases.length ? [kind("dbrows", t("New rows"), t("Database"), settings.databases[0].slug)] : [],
      ...named("signal", signals.filter(s => s.name !== ALERT), () => t("Sent by your apps"))],
    source: () => [...settings.metrics ? [kind("metric", t("Metric"), "Prometheus")] : [], ...settings.logs ? [kind("logs", "Logs", "Loki")] : [], ...bases("dbread", settings.databases)],
    actionable: () => [kind("http", "HTTP", t("Web"), "GET"), ...["Tisserin", "Grafana", t("Your apps")].flatMap(group => named("action", actions.filter(a => madeBy(a) === group).map(a => group === t("Your apps") ? withApp(a) : a), () => group)), ...bases("dbwrite", settings.databases.filter(d => d.write)),
      ...agents.map(a => ({ value: `agent:${a.slug}`, type: "agent", start: a.slug, title: a.name, detail: t("Agents (deprecated)") }))],
  }[role]()
  const groups = [...new Set(found.map(k => k.detail))]
  return groups.flatMap(group => found.filter(k => k.detail === group))
}
export const kindOf = (type, value) => ["signal", "agent", "action", "dbread", "dbwrite"].includes(type) ? `${type}:${value}` : type

/** What the add menu offers: [title, items]. */
export function catalog(tools, inGroup = false, own = null) {
  const simple = (...types) => types.map(type => ({ type, value: "", label: TYPES[type].label }))
  const set = (type, value) => ({ type, value, label: TYPES[type].label })
  const role = (type, hint) => !(inGroup && type === "trigger") && kindsOf(type, tools).length ? [{ ...set(type, ""), hint }] : []
  return [
    [t("Connect"), [...role("trigger", t("when…")), ...role("source", t("read…")), ...role("actionable", t("do…"))]],
    [t("Write"), simple("prompt", "text", "json", "schema", "note")],
    [t("Flow"), [set("if", "is"), set("foreach", ""), set("collect", "items"), ...simple("union", "preview", ...inGroup ? [] : ["in", "out"])]],
    [t("Values"), [set("integer", "0"), set("math", "add"), set("bool", ""), set("keyvalue", "get"), set("tojson", "1")]],
    [t("Text"), [set("split", "first"), set("strip", "both"), set("replace", ""), set("contains", ""), set("length", "characters"), set("count", "")]],
    [inGroup ? t("Group") : t("Groups"), inGroup ? simple("input", "output") : settings.groups.map(g => ({ type: "linked", value: String(g.id), label: g.name }))],
    ...inGroup ? [] : [[t("Workflows"), settings.calls.filter(c => c.id !== own).map(c => ({ type: "call", value: String(c.id), label: c.name }))]],
  ]
}
/** What a search also finds: a node with its choice already made. */
export const ready = tools => ["trigger", "source", "actionable"].flatMap(role => kindsOf(role, tools).map(({ type, start, title, detail }) => ({ type, value: start, label: title, hint: detail })))

/** The cables of a node that becomes another: those that still fit, by its first output when theirs is gone. */
export function become(id, type, value, nodes, edges) {
  // The same query, for another database.
  const params = isQuery(type) && nodes.find(n => n.id === id)?.data.params.sql ? nodes.find(n => n.id === id).data.params : {}
  const inputs = inputsOf({ type, data: { value, params } }), outputs = outputsOf(type, value)
  const kept = edges.filter(e => e.target !== id || (e.targetHandle ?? "") in inputs)
    .map(e => e.source !== id || (e.sourceHandle ?? "") in outputs ? e : link({ ...e, sourceHandle: firstOutput(type, value) }))
  return { nodes: nodes.map(n => n.id === id ? { ...n, type, data: { ...n.data, value, params } } : n), edges: [...new Map(kept.map(e => [e.id, e])).values()] }
}

const isStatic = (node, edges) => isData(node.type) && !edges.some(e => e.target === node.id)
/** An output of a linked group carries only data when nothing starts what is behind it. */
export function outputKind(node, edges, handle) {
  const group = node.type === "linked" && groupOf(node.data.value)
  if (!group) return isStatic(node, edges) ? "data" : "data-trigger"
  const { nodes, edges: held } = toFlow(group), before = held.filter(e => e.target === handle).map(e => nodes.find(n => n.id === e.source))
  return before.length && before.every(n => isStatic(n, held)) ? "data" : "data-trigger"
}

export function cableKind(edge, nodes, edges) {
  const [source, target] = [edge.source, edge.target].map(id => nodes.find(n => n.id === id))
  if (!source || !target) return "data"
  const sent = outputKind(source, edges, edge.sourceHandle)
  const accepted = inputsOf(target)[edge.targetHandle ?? ""]?.[1]
  return sent === "data" || !accepted ? "data" : accepted
}

export const link = ({ source, target, sourceHandle, targetHandle }) => ({
  id: `${source}:${sourceHandle ?? ""}>${target}@${targetHandle ?? ""}`, source, target,
  sourceHandle: sourceHandle || null, targetHandle: targetHandle || null })

const clean = ({ value = "", params, wait = true, off = false }) => ({ value, params: params ?? {}, wait, off })

/** A place for each node, from left to right: a column for each rank, each node level with those that lead to it. */
export function arrange(nodes, edges, sizeOf = () => ({})) {
  const rank = new Map(), into = id => edges.filter(e => e.target === id), from = id => edges.filter(e => e.source === id)
  const rankOf = id => {
    if (!rank.has(id)) rank.set(id, Math.max(-1, ...into(id).map(e => rankOf(e.source))) + 1)
    return rank.get(id)
  }
  nodes.forEach(n => rankOf(n.id))
  // What nothing starts stands next to what it serves.
  const ranks = new Map(nodes.map(({ id }) => [id, !into(id).length && from(id).length ? Math.min(...from(id).map(e => rank.get(e.target))) - 1 : rank.get(id)]))
  const places = {}
  let x = 0
  for (const column of [...new Set(ranks.values())].sort((a, b) => a - b)) {
    const wanted = id => {
      const before = into(id).filter(e => places[e.source])
      return before.length ? before.reduce((sum, e) => sum + places[e.source].y, 0) / before.length : null
    }
    const found = nodes.filter(n => ranks.get(n.id) === column).map(({ id }) => ({ id, y: wanted(id), size: { width: 288, height: 220, ...sizeOf(id) } }))
    let y = -Infinity
    for (const one of found.sort((a, b) => (a.y ?? Infinity) - (b.y ?? Infinity) || 0)) {
      y = Math.max(y, one.y ?? (y === -Infinity ? 0 : y))
      places[one.id] = { x, y: Math.round(y) }
      y += one.size.height + 60
    }
    x += Math.max(...found.map(f => f.size.width)) + 112
  }
  return places
}

export const NOTE = { width: 320, height: 96 }
export function toFlow({ graph, layout = {} }) {
  const places = { ...arrange(graph.nodes.filter(n => n.type !== "note"), graph.edges), ...layout }
  return {
    nodes: graph.nodes.map(({ id, type, ...rest }) => (
      { id, type, position: { x: places[id]?.x ?? 0, y: places[id]?.y ?? -160 }, data: { ...clean(rest), collapsed: places[id]?.collapsed ?? false },
        ...type === "note" && { width: places[id]?.width ?? NOTE.width, height: places[id]?.height ?? NOTE.height, zIndex: -1 } })), // behind the nodes it may surround
    edges: graph.edges.map(({ source, output, target, input }) => link({ source, target, sourceHandle: output, targetHandle: input })),
  }
}

/** The nodes and the cables a run that starts at this node can come to. A "collect" that waits ends it: what it holds leaves in another run. */
export function reach(start, nodes, edges) {
  const seen = new Set([start]), cables = new Set(), byId = Object.fromEntries(nodes.map(n => [n.id, n]))
  for (const current of seen) {
    const { type, data } = byId[current] ?? {}
    if (current === start || type !== "collect" || data.value === "items" || data.off)
      for (const e of edges) if (e.source === current) { seen.add(e.target); cables.add(e.id) }
  }
  return { nodes: seen, cables }
}

/** graph: what the engine runs; layout: where the editor draws it. */
export const fromFlow = (nodes, edges) => ({
  graph: {
    nodes: nodes.map(({ id, type, data }) => ({ id, type, ...clean(data) })),
    edges: edges.map(({ source, sourceHandle, target, targetHandle }) => (
      { source, output: sourceHandle ?? "", target, input: targetHandle ?? "" })),
  },
  layout: Object.fromEntries(nodes.map(({ id, type, position, data, width, height }) => (
    [id, { x: Math.round(position.x), y: Math.round(position.y), collapsed: data.collapsed ?? false, ...type === "note" && { width: Math.round(width), height: Math.round(height) } }]))),
})

// The order of the keys sent by the server does not count, nor the default values it omits.
const sorted = value => value && typeof value === "object"
  ? Object.entries(value).map(([key, inner]) => [key, sorted(inner)]).sort() : value
// A node or a cable that changes is a new object: the others are not read again.
const signed = new WeakMap()
function sign(item, read) {
  if (!signed.has(item)) signed.set(item, JSON.stringify(read(item)))
  return signed.get(item)
}
const signNode = node => { const { graph, layout } = fromFlow([node], []); return [sorted(graph.nodes[0]), sorted(layout[node.id])] }
const signEdge = edge => sorted(fromFlow([], [edge]).graph.edges[0])
export const signature = (name, { nodes, edges }) =>
  `${JSON.stringify(name)}[${nodes.map(n => sign(n, signNode))}][${edges.map(e => sign(e, signEdge))}]`

function leadsTo(edges, from, to) {
  const seen = new Set(), todo = [from]
  while (todo.length) {
    const current = todo.pop()
    if (current === to) return true
    if (seen.has(current)) continue
    seen.add(current)
    todo.push(...edges.filter(e => e.source === current).map(e => e.target))
  }
  return false
}

export function canConnect(cable, nodes, edges) {
  const [source, target] = [cable.source, cable.target].map(id => nodes.find(n => n.id === id))
  if (!source || !target) return false
  return (cable.targetHandle ?? "") in inputsOf(target)
    && (cable.sourceHandle ?? "") in outputsOf(source.type, source.data?.value)
    && !edges.some(e => e.id === link(cable).id || isSingle(target, cable.targetHandle) && e.target === cable.target && e.targetHandle === cable.targetHandle)
    && !leadsTo(edges, target.id, source.id)
}

/** The cable between a socket dragged to nowhere and the node chosen in the menu; null when they do not fit. */
export function cableTo(from, node, nodes, edges) {
  if (from.type === "source") {
    const source = nodes.find(n => n.id === from.node)
    const input = node.type === "union" ? isStatic(source, edges) ? "aggregate" : "trigger" : node.type === "tojson" ? "value1" : node.type === "http" && isStatic(source, edges) ? node.data?.value === "GET" ? "url" : "body" : node.type === "linked" ? Object.keys(inputsOf(node))[0] : ""
    return input in inputsOf(node) ? link({ source: from.node, sourceHandle: from.handle, target: node.id, targetHandle: input }) : null
  }
  return link({ source: node.id, sourceHandle: firstOutput(node.type, node.data?.value), target: from.node, targetHandle: from.handle })
}

/** The cables once a node is put on one of them, which then goes through it; null when it does not fit, or is already linked. */
export function through(edge, node, nodes, edges) {
  if (edge.source === node.id || edge.target === node.id || edges.some(e => e.source === node.id || e.target === node.id && !isSingle(node, e.targetHandle))) return null
  const others = edges.filter(e => e.id !== edge.id)
  const before = cableTo({ type: "source", node: edge.source, handle: edge.sourceHandle }, node, nodes, others)
  if (!before || !canConnect(before, nodes, others)) return null
  const after = link({ source: node.id, sourceHandle: firstOutput(node.type, node.data?.value), target: edge.target, targetHandle: edge.targetHandle })
  return canConnect(after, nodes, [...others, before]) ? [...others, before, after] : null
}
