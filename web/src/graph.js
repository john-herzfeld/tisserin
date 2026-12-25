// Between what is saved (graph, which the engine runs, and layout, for the editor) and React Flow. The server checks everything again (graph.py): these rules only avoid mistakes.

import { when } from "./api.js"
import { morning } from "./schedule.js"
import { settings, t } from "./settings.js"

// In the order of the add menu.
export const FAMILIES = {
  app: { label: t("Apps"), color: "#b45309" },
  time: { label: t("Time"), color: "#be185d" },
  actionable: { label: t("Actionable"), color: "#15803d" },
  sources: { label: t("Sources"), color: "#0f766e" },
  data: { label: t("Data"), color: "#1d4ed8" },
  transform: { label: t("Transform"), color: "#6d28d9" },
  text: { label: t("Text"), color: "#a21caf" },
}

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
  signal: { label: t("Signal"), family: "app", inputs: {} },
  cron: { label: "Cron", family: "time", inputs: {} },
  date: { label: t("Date"), family: "time", inputs: {} },
  event: { label: t("Event"), family: "time", inputs: {} },
  agent: { label: t("Agent"), family: "actionable", inputs: ACTIVATED },
  action: { label: t("Action"), family: "actionable", inputs: ACTIVATED },
  alert: { label: t("Alert"), family: "sources", inputs: {} },
  kafka: { label: "Kafka", family: "sources", inputs: {} },
  logs: { label: "Logs", family: "sources", inputs: TRIGGERED },
  metric: { label: t("Metric"), family: "sources", inputs: TRIGGERED },
  prompt: { label: "Prompt", family: "data", inputs: TRIGGERED },
  json: { label: "JSON", family: "data", inputs: TRIGGERED },
  http: { label: "HTTP", family: "data", inputs: TRIGGERED },
  union: { label: t("Union"), family: "transform", inputs: { trigger: [t("Trigger"), "data-trigger"], aggregate: [t("Data"), "data"] } },
  if: { label: t("If"), family: "transform", inputs: { "": [t("Data"), "data-trigger"], value: [t("Value"), "data"] } },
  foreach: { label: t("For Each"), family: "transform", inputs: { "": [t("List"), "data-trigger"] } },
  collect: { label: t("Collect"), family: "transform", inputs: { "": [t("Item"), "data-trigger"] } },
  math: { label: t("Math"), family: "transform", inputs: { "": ["A", "data-trigger"], value: ["B", "data"] } },
  keyvalue: { label: t("Key Value"), family: "transform", inputs: { "": ["JSON", "data-trigger"], key: [t("Key"), "data"] } },
  preview: { label: t("Preview"), family: "transform", inputs: { "": [t("Data"), "data-trigger"] } },
  tojson: { label: t("To JSON"), family: "transform", inputs: { key1: [t("Key"), "data"], value1: [t("Value"), "data-trigger"] } },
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
/** The sockets on the left of a node: those of its type, or those of its settings. */
export function inputsOf({ type, data }) {
  if (type === "keyvalue" && data?.value === "set") return { ...TYPES.keyvalue.inputs, value: [t("Value"), "data"] }
  if (type === "split" && data?.value === "number") return { ...TYPES.split.inputs, number: [t("Number"), "data"] }
  if (type === "if" && ALONE.includes(data?.value)) return { "": TYPES.if.inputs[""] }
  if (type === "math" && data?.value === "round") return { "": TYPES.math.inputs[""], value: [t("Decimals"), "data"] }
  if (type === "tojson" && data) return Object.fromEntries(pairsOf(data.value).flatMap(n => [["key" + n, [t("Key"), "data"]], ["value" + n, [t("Value"), "data-trigger"]]]))
  return TYPES[type].inputs
}
/** A socket that takes one cable, or else what is typed in it. */
export const isSetting = handle => !["", "trigger", "aggregate"].includes(handle ?? "")

const GRAFANA = "grafana" // an app like another for the engine, a family here
export const FOLDER = "folder:"
export const outputsOf = type => ({ alert: { firing: t("Start"), resolved: t("End") }, event: { start: t("Start"), end: t("End") }, if: { true: t("True"), false: t("False") } })[type] ?? { "": null }
export const firstOutput = type => Object.keys(outputsOf(type))[0]
export const isData = type => ["prompt", "json", "http", "logs", "metric"].includes(type)
export const appOf = name => name.split(".")[0]
export const appName = app => [...settings.signals, ...settings.actions].find(item => item.app === app)?.appLabel ?? app.charAt(0).toUpperCase() + app.slice(1)
export const familyOf = (type, value) => type === "action" && appOf(value) === GRAFANA ? "sources" : TYPES[type].family
const appsOf = list => [...new Set(list.map(item => item.app))].filter(app => app !== GRAFANA)

const CATEGORY = "category:"
const EVENT_FIELDS = ["title", "category", "place", "start", "end", "calendar", "guests", "url", "description"]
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

/** What can be chosen in a node: [{ value, title, detail, hint, note, count }]. */
export function choicesFor(type, value, { agents, signals, actions, monitoring: { rules, events } }) {
  if (type === "agent") return agents.map(a => ({ value: a.slug, title: a.name }))
  if (type === "event") return eventsOf(events)
  if (type === "alert") {
    const folders = [...new Set(rules.map(r => r.folder))]
    return [...rules.map(r => ({ value: r.name, title: r.title, detail: r.folder, hint: [r.help, ...r.firing].filter(Boolean).join("\n"), count: r.count }))
      .sort((a, b) => (b.count > 0) - (a.count > 0) || a.title.localeCompare(b.title, settings.lang)),
      ...folders.map(folder => ({ value: FOLDER + folder, title: t("All: {folder}", { folder }), detail: folder,
        count: rules.filter(r => r.folder === folder).reduce((sum, r) => sum + r.count, 0) }))]
  }
  const list = { signal: signals, action: actions }[type] ?? []
  return list.filter(item => !value || item.app === appOf(value)).map(item => (
    { value: item.name, title: item.label, detail: appName(item.app) }))
}

/** The {{…}} brought by what starts the workflow. alert: a label of an alert. */
export function variables(nodes, signals, rules) {
  const found = nodes.flatMap(({ type, value, params }) => {
    if (type === "signal") return (signals.find(s => s.name === value)?.fields ?? []).map(name => ({ name }))
    if (type === "kafka") return Object.keys(params).filter(name => name !== "text").map(name => ({ name }))
    if (type === "event") return EVENT_FIELDS.map(name => ({ name }))
    if (type !== "alert") return []
    const labels = rules.filter(r => r.name === value || FOLDER + r.folder === value).flatMap(r => r.labels)
    return [...labels, "severity", "title", "folder"].map(name => ({ name, alert: true }))
  })
  return [...new Map(found.map(field => [field.name, field])).values()]
}

/** What the add menu offers. An app is added by its name: its signal, or its action, is chosen in the node. */
export function catalog({ signals, actions }) {
  const simple = (...types) => types.map(type => ({ type, value: "", label: TYPES[type].label }))
  const apps = (type, list) => appsOf(list).map(app => ({ type, value: app, label: appName(app) }))
  return [
    ["app", apps("signal", signals)],
    ["time", [{ type: "cron", value: "0 9 * * *", label: "Cron" }, { type: "date", value: morning({ in: 1 }), label: t("Date") },
      ...settings.calendars.length ? [{ type: "event", value: "", label: t("Event"), output: "start" }] : []]],
    ["actionable", [...simple("agent"), ...apps("action", actions)]],
    ["sources", [...settings.alerts ? [{ type: "alert", value: "", label: t("Alert"), output: "firing" }] : [],
      ...simple(...settings.kafka ? ["kafka"] : [], ...settings.logs ? ["logs"] : [], ...settings.metrics ? ["metric"] : []),
      ...actions.filter(a => a.app === GRAFANA).map(a => ({ type: "action", value: a.name, label: a.label === "Silence" ? t("Silence") : t("Annotate") }))]],
    ["data", simple("prompt", "json", "http")],
    ["transform", [...simple("union"), { type: "if", value: "is", label: t("If"), output: "true" }, { type: "foreach", value: "20", label: t("For Each") }, { type: "collect", value: "items", label: t("Collect") },
      { type: "math", value: "add", label: t("Math") }, { type: "keyvalue", value: "get", label: t("Key Value") }, { type: "tojson", value: "1", label: t("To JSON") }, ...simple("preview")]],
    ["text", [["split", "first"], ["strip", "both"], ["replace", ""], ["contains", ""], ["length", "characters"], ["count", ""]].map(([type, value]) => ({ type, value, label: TYPES[type].label }))],
  ]
}

const isStatic = (node, edges) => isData(node.type) && !edges.some(e => e.target === node.id)
export const outputKind = (node, edges) => isStatic(node, edges) ? "data" : "data-trigger"

export function cableKind(edge, nodes, edges) {
  const [source, target] = [edge.source, edge.target].map(id => nodes.find(n => n.id === id))
  if (!source || !target) return "data"
  const sent = outputKind(source, edges)
  const accepted = inputsOf(target)[edge.targetHandle ?? ""]?.[1]
  return sent === "data" || !accepted ? "data" : accepted
}

export const link = ({ source, target, sourceHandle, targetHandle }) => ({
  id: `${source}:${sourceHandle ?? ""}>${target}@${targetHandle ?? ""}`, source, target,
  sourceHandle: sourceHandle || null, targetHandle: targetHandle || null })

const clean = ({ value = "", params, wait = true, off = false }) => ({ value, params: params ?? {}, wait, off })

/** A place for each node without one (workflow made outside the editor): a column for each rank, from left to right. */
function arrange(graph) {
  const rank = new Map()
  const rankOf = id => {
    if (!rank.has(id)) rank.set(id, Math.max(-1, ...graph.edges.filter(e => e.target === id).map(e => rankOf(e.source))) + 1)
    return rank.get(id)
  }
  const rows = {}
  return Object.fromEntries(graph.nodes.map(({ id }) => {
    const column = rankOf(id)
    rows[column] = (rows[column] ?? -1) + 1
    return [id, { x: column * 460, y: rows[column] * 280 }]
  }))
}

export function toFlow({ graph, layout = {} }) {
  const places = { ...arrange(graph), ...layout }
  return {
    nodes: graph.nodes.map(({ id, type, ...rest }) => (
      { id, type, position: { x: places[id].x, y: places[id].y }, data: { ...clean(rest), collapsed: places[id].collapsed ?? false } })),
    edges: graph.edges.map(({ source, output, target, input }) => link({ source, target, sourceHandle: output, targetHandle: input })),
  }
}

/** graph: what the engine runs; layout: where the editor draws it. */
export const fromFlow = (nodes, edges) => ({
  graph: {
    nodes: nodes.map(({ id, type, data }) => ({ id, type, ...clean(data) })),
    edges: edges.map(({ source, sourceHandle, target, targetHandle }) => (
      { source, output: sourceHandle ?? "", target, input: targetHandle ?? "" })),
  },
  layout: Object.fromEntries(nodes.map(({ id, position, data }) => (
    [id, { x: Math.round(position.x), y: Math.round(position.y), collapsed: data.collapsed ?? false }]))),
})

// The order of the keys sent by the server does not count, nor the default values it omits.
const sorted = value => value && typeof value === "object"
  ? Object.entries(value).map(([key, inner]) => [key, sorted(inner)]).sort() : value
export const signature = (name, { nodes, edges }) => {
  const { graph, layout } = fromFlow(nodes, edges)
  return JSON.stringify([name, graph.nodes.map(n => [sorted(n), sorted(layout[n.id])]), graph.edges.map(sorted)])
}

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
    && (cable.sourceHandle ?? "") in outputsOf(source.type)
    && !edges.some(e => e.id === link(cable).id || isSetting(cable.targetHandle) && e.target === cable.target && e.targetHandle === cable.targetHandle)
    && !leadsTo(edges, target.id, source.id)
}

/** The cable between a socket dragged to nowhere and the node chosen in the menu; null when they do not fit. */
export function cableTo(from, node, item, nodes, edges) {
  if (from.type === "source") {
    const source = nodes.find(n => n.id === from.node)
    const input = node.type === "union" ? isStatic(source, edges) ? "aggregate" : "trigger" : node.type === "tojson" ? "value1" : ""
    return input in inputsOf(node) ? link({ source: from.node, sourceHandle: from.handle, target: node.id, targetHandle: input }) : null
  }
  return link({ source: node.id, sourceHandle: item.output, target: from.node, targetHandle: from.handle })
}

/** The cables once a node is put on one of them, which then goes through it; null when it does not fit, or is already linked. */
export function through(edge, node, nodes, edges) {
  if (edge.source === node.id || edge.target === node.id || edges.some(e => e.source === node.id || e.target === node.id && !isSetting(e.targetHandle))) return null
  const others = edges.filter(e => e.id !== edge.id)
  const before = cableTo({ type: "source", node: edge.source, handle: edge.sourceHandle }, node, {}, nodes, others)
  if (!before || !canConnect(before, nodes, others)) return null
  const after = link({ source: node.id, sourceHandle: firstOutput(node.type), target: edge.target, targetHandle: edge.targetHandle })
  return canConnect(after, nodes, [...others, before]) ? [...others, before, after] : null
}
