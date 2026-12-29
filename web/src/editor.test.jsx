// The editor in jsdom, with a fake server.
import assert from "node:assert/strict"
import { after, beforeEach, test } from "node:test"
import { JSDOM } from "jsdom"

const dom = new JSDOM("<!doctype html><div id=planner></div>", { url: "http://localhost:7474/", pretendToBeVisual: true })
const { window } = dom
for (const key of ["window", "document", "localStorage", "sessionStorage", "HTMLElement", "SVGElement", "Element", "Node", "MouseEvent", "KeyboardEvent",
  "Event", "getComputedStyle", "MutationObserver", "requestAnimationFrame", "cancelAnimationFrame"])
  Object.defineProperty(globalThis, key, { value: key === "window" ? window : typeof window[key] === "function" && !/^[A-Z]/.test(key)
    ? window[key].bind(window) : window[key], configurable: true, writable: true })
globalThis.addEventListener = window.addEventListener.bind(window)
globalThis.removeEventListener = window.removeEventListener.bind(window)
globalThis.confirm = () => true
globalThis.IS_REACT_ACT_ENVIRONMENT = true
globalThis.ResizeObserver = window.ResizeObserver = class {
  constructor(callback) { this.callback = callback }
  observe(target) { queueMicrotask(() => this.callback([{ target, contentRect: { width: 280, height: 150 } }], this)) }
  unobserve() {}
  disconnect() {}
}
globalThis.DOMMatrixReadOnly = window.DOMMatrixReadOnly = class { m22 = 1 }
for (const [key, value] of [["offsetWidth", 280], ["offsetHeight", 150]])
  Object.defineProperty(window.HTMLElement.prototype, key, { get: () => value })
window.SVGElement.prototype.getBBox = () => ({ x: 0, y: 0, width: 0, height: 0 })
document.elementFromPoint = () => null

const touch = { matches: false, listeners: new Set(), addEventListener: (_, f) => touch.listeners.add(f), removeEventListener: (_, f) => touch.listeners.delete(f),
  set(matches) { touch.matches = matches } }
globalThis.matchMedia = () => touch
const { act } = await import("react")
const { createRoot } = await import("react-dom/client")
const { settings } = await import("./settings.js")
Object.assign(settings, { timezone: "Europe/Paris", address: "https://tisserin.example", alerts: true, logs: true, metrics: true, kafka: true, calendars: [{ slug: "team", name: "Our team" }], databases: [{ slug: "shop", name: "Shop", write: true }, { slug: "crm", name: "CRM", write: false }], agents: [{ name: "Review <b>", slug: "a1" }],
  signals: [{ name: "news.briefing", app: "news", topic: "signals.news.briefing", fields: ["reader", "hour"] }],
  actions: [{ name: "news.recent-items", app: "news", label: "Recent items", fields: ["days"] }, { name: "grafana.silence", app: "grafana", label: "Silence", fields: ["hours", "until"], datetimes: ["until"] },
    { name: "grafana.annotate", app: "grafana", label: "Annotate", fields: [] },
    { name: "plugin.tickets", app: "plugin", label: "New ticket", passes: true, fields: ["team", "level", "title"], form: [
      { name: "team", label: "Team", type: "checkboxes", choices: [["ops", "Operations"], ["dev", "Development"]], default: null },
      { name: "level", label: "Level", type: "choice", choices: [["low", "low"], ["high", "high"]], default: "low" },
      { name: "title", label: "Title", type: "text", choices: [], default: "", firstLine: true }] }] })
const { App } = await import("./app.jsx")
const { arrange, become, cableKind, canConnect, fromFlow, holesOf, inputsOf, placeholders, reach, link: cableOf, signature, through, toFlow } = await import("./graph.js")

const { redo, remember, undo } = await import("./history.js")
const { routes, unmoved } = await import("./routes.js")
const { nameFor, pathsOf } = await import("./kafka.jsx")
const { pretty } = await import("./preview.jsx")
const { buildLogs, buildMetric, parseLogs, parseMetric } = await import("./grafana.jsx")
const { buildCron, morning, parseCron } = await import("./schedule.js")

const GRAPH = {
  nodes: [{ id: "c", type: "cron", value: "0 9 * * *" }, { id: "p", type: "prompt", value: "Hello" }, { id: "a", type: "agent", value: "a1" }],
  edges: [{ source: "c", target: "p" }] }
let server, calls, root

const json = (status, body) => ({ ok: status < 400, status, type: "basic", json: async () => structuredClone(body) })
globalThis.fetch = async (url, { method, body }) => {
  const path = url.replace("/api/", "")
  const data = body && JSON.parse(body)
  calls.push([method, path, data])
  if (server.refuse?.[method]) return server.refuse[method]
  if (path === "home") return json(200, { health: { database: 3, engines: 1, workers: 2, places: 8, busy: 3, waiting: 0, inbox: 0 }, coming: [], last: [], failed: [],
    workflows: server.workflows.map(({ id, name, enabled, graph }) => ({ id, name, enabled, next_at: null, runs: [], starts: graph.nodes.filter(n => n.type === "cron") })), ...server.home })
  if (path === "workflows" && method !== "POST") return json(200, server.workflows)
  if (path === "workflows") {
    server.workflows.push({ id: 9, name: data.name, version: 1, enabled: false, triggers: [], graph: data.graph, layout: data.layout })
    return json(201, server.workflows.at(-1))
  }
  if (path === "groups" && method === "POST") { server.groups.push({ id: 5, version: 1, workflows: [], ...data }); return json(201, { id: 5 }) }
  if (path === "groups") return json(200, server.groups)
  if (path === "calls") return json(200, server.calls)
  if (path.startsWith("groups/")) { const found = server.groups.find(g => path === `groups/${g.id}`); Object.assign(found, data, { version: found.version + 1 }); return { ...json(204), ok: true } }
  if (path === "grafana") return server.grafana
  if (path === "events") return json(200, server.events)
  if (path === "logs") return json(200, ["web", "shop-api-1", "shop-web-1"])
  if (path === "metrics") return json(200, [{ name: "tasks_finished_total", help: "Tasks that ended", counter: true }, { name: "node_load1", help: "", counter: false }])
  if (path.startsWith("metrics/")) return json(200, path.endsWith("node_load1") ? { host: ["mars", "venus"] } : {})
  if (path === "topics") return json(200, ["bank.events", "orders.events"])
  if (path.startsWith("topics/")) return json(200, path.endsWith("orders.events") ? { message: { order: { id: 42, lines: [{ name: "pen" }] }, id: 7 } } : {})
  if (path.endsWith("/tables")) return json(200, [{ name: "orders", columns: ["id"] }, { name: "visits", columns: ["came", "left"] }])
  if (path.startsWith("databases/")) return json(200, { text: "[]" })
  if (path.startsWith("try")) return json(200, { text: "one line" })
  if (path.startsWith("cron")) return json(200, "2026-12-25T08:00:00Z")
  if (path.includes("/steps/")) return json(200, { input: "Go", output: "all good", error: "", url: "" })
  if (path === "config") return json(200, { ...server.offer })
  if (path === "changes") return json(200, server.changes)
  if (path === "settings" && method === "GET") return json(200, server.settings)
  if (path === "access/tokens") return json(201, { token: "tis_once" })
  if (path.startsWith("access/") || path.startsWith("settings") || path.startsWith("changes/")) return { ...json(204), ok: true }
  if (["schemas", "prompts"].includes(path)) return json(200, server[path] ?? [])
  if (/^(schemas|prompts)\//.test(path)) {
    const [kind, name, check] = path.split("/"), effects = server.effects ?? []
    if (!check) server[kind] = [...(server[kind] ?? []).filter(s => s.name !== name), { name, content: data.content, version: data.version + 1 }]
    return json(200, effects)
  }
  if (path.endsWith("/runs")) return method === "POST" ? json(201, { id: "r" }) : json(200, server.runs)
  const workflow = server.workflows.find(w => path === `workflows/${w.id}`)
  if (!workflow) return json(404, { detail: "This workflow no longer exists." })
  if (method === "PUT") Object.assign(workflow, data, { version: data.version + 1 })
  if (method === "DELETE") { server.workflows = server.workflows.filter(w => w !== workflow); return { ...json(204), ok: true } }
  return json(200, workflow)
}

const settle = () => act(() => new Promise(resolve => setTimeout(resolve, 60)))
async function mount() {
  root = createRoot(document.getElementById("planner"))
  await act(async () => root.render(<App />))
  await settle()
}
const all = selector => [...document.querySelectorAll(selector)]
const button = text => all("button").find(b => b.textContent.trim() === text || b.getAttribute("aria-label") === text)
const click = async element => { await act(async () => element.click()); await settle() }
async function type(element, value) {
  const prototype = Object.getPrototypeOf(element)
  await act(async () => {
    Object.getOwnPropertyDescriptor(prototype, "value").set.call(element, value)
    element.dispatchEvent(new window.Event("input", { bubbles: true }))
  })
}
const rightClick = async (x = 300, y = 200) => {
  await act(async () => document.querySelector(".react-flow__pane").dispatchEvent(
    new window.MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: x, clientY: y })))
  await settle()
}
async function addNode(family, label) {
  await rightClick()
  await click(all(`.add-menu [aria-label="${family}"] button`).find(b => b.querySelector(".truncate").textContent === label))
}
const addRole = async (role, kind) => { await addNode("Connect", role); await pick(kind) }
const press = async (key, options = {}) => {
  await act(async () => document.body.dispatchEvent(new window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true, ...options })))
  await settle()
}
const saves = () => calls.filter(([method]) => method === "PUT").map(([, , body]) => body)

// Otherwise the refresh of the runs keeps the process alive.
after(async () => {
  await act(async () => root.unmount())
  window.close()
})
beforeEach(async () => {
  if (root) await act(async () => root.unmount())
  localStorage.clear()
  calls = []
  const rule = (name, folder, count) => ({ name, title: `Rule ${name}`, folder, count, help: "", firing: [], labels: ["host"] })
  server = { groups: [], calls: [], runs: [], events: { problems: {}, events: [] }, grafana: json(200, [rule("ram", "machines", 2), rule("cpu", "machines", 0), rule("échec", "jobs", 0)]), workflows: [
    { id: 1, name: "News", version: 3, enabled: false, triggers: [], graph: GRAPH },
    { id: 2, name: "Other", version: 1, enabled: true, triggers: [], graph: { nodes: [], edges: [] } }] }
})

test("what can be linked, and the kinds of cable", () => {
  const nodes = ["signal", "alert", "cron", "prompt", "json", "logs", "agent", "action", "union", "if"].map(t => ({ id: t, type: t })).concat({ id: "b", type: "agent" })
  const cable = text => {
    const [from, to] = text.split(">"), [source, sourceHandle = null] = from.split(":"), [target, targetHandle = null] = to.split("@")
    return { id: `${source}:${sourceHandle ?? ""}>${target}@${targetHandle ?? ""}`, source, sourceHandle, target, targetHandle }
  }
  const ok = (text, ...edges) => canConnect(cable(text), nodes, edges.map(cable))
  for (const text of ["cron>prompt", "cron>agent", "agent>prompt", "agent>b", "signal>agent", "alert:firing>union@trigger", "agent>if", "if:true>b", "if:false>b", "prompt>union@aggregate", "action>agent", "alert:firing>logs", "logs>union@aggregate"])
    assert.ok(ok(text), text)
  for (const text of ["if>b", "signal:s>agent", "alert:x>agent", "cron:s>agent", "alert>agent", "agent>alert", "agent>cron", "prompt>union", "prompt>agent@trigger", "agent>agent"])
    assert.ok(!ok(text), text)
  assert.ok(!ok("b>agent", "agent>b") && !ok("agent>b", "agent>b") && !ok("union>agent", "agent>union@aggregate"))
  assert.ok(ok("alert:firing>agent", "alert:resolved>agent"), "two outputs to the same input")
  const kind = (text, ...edges) => cableKind(cable(text), nodes, [text, ...edges].map(cable))
  assert.equal(kind("cron>prompt"), "trigger")
  assert.equal(kind("prompt>agent"), "data")
  assert.equal(kind("prompt>agent", "cron>prompt"), "data-trigger")
  assert.equal(kind("signal>agent"), "data-trigger")
  assert.equal(kind("cron>union@trigger"), "data-trigger")
  assert.equal(kind("agent>union@aggregate"), "data")
})

test("the graph, there and back", () => {
  const flow = toFlow({ graph: GRAPH, layout: { p: { x: 5, y: 6, collapsed: true } } })
  assert.deepEqual(flow.nodes.map(n => n.position), [{ x: 0, y: 0 }, { x: 5, y: 6 }, { x: 0, y: 280 }]) // the others are arranged
  const saved = fromFlow(flow.nodes, flow.edges)
  assert.deepEqual(saved.layout.p, { x: 5, y: 6, collapsed: true })
  assert.deepEqual(Object.keys(saved.graph.nodes[1]), ["id", "type", "value", "params", "wait", "off"])
  assert.equal(signature("x", toFlow(saved)), signature("x", flow))
})

test("open, edit, save", async () => {
  await mount()
  await click(button("News"))
  assert.equal(all("[data-node]").length, 3)
  assert.ok(button("Save").disabled, "nothing to save when opened")
  assert.ok(document.body.textContent.includes("Review <b>"))
  await type(document.querySelector("textarea"), "Good evening")
  assert.ok(document.querySelector("[title='Unsaved changes']"))
  await click(button("Save"))
  const [body] = saves()
  assert.equal(body.version, 3)
  assert.equal(body.graph.nodes[1].value, "Good evening")
  assert.ok(button("Save").disabled)
  await addNode("Flow", "Union")
  await act(async () => window.dispatchEvent(new window.KeyboardEvent("keydown", { key: "s", ctrlKey: true, cancelable: true })))
  await settle()
  assert.equal(saves().length, 2)
  assert.equal(saves()[1].version, 4)
  assert.equal(saves()[1].graph.nodes.at(-1).type, "union")
  assert.equal(saves()[1].graph.nodes.at(-1).wait, true)
})

test("link two nodes and remove one", async () => {
  await mount()
  await click(button("News"))
  const handle = (id, kind) => document.querySelector(`[data-node=${id}] .react-flow__handle.${kind}`)
  await click(handle("p", "source"))
  document.elementFromPoint = () => handle("a", "target")
  await click(handle("a", "target"))
  document.elementFromPoint = () => null
  await click(button("Save"))
  assert.deepEqual(saves()[0].graph.edges, [
    { source: "c", output: "", target: "p", input: "" }, { source: "p", output: "", target: "a", input: "" }])
  await click(document.querySelector("[data-node=p] [aria-label='Delete this node']"))
  await click(button("Save"))
  assert.deepEqual(saves()[1].graph.edges, [])
  assert.equal(saves()[1].graph.nodes.length, 2)
})

test("the bar holds no workflow; what is not saved stays in the list, on top", async () => {
  await mount()
  const bar = () => all(".app-bar button").map(b => b.textContent), names = () => all(".home-line .home-open").map(b => b.textContent)
  await click(button("Other"))
  assert.deepEqual(bar(), ["Workflows", "Settings"])
  await click(button("Back"))
  await click(button("New workflow"))
  await addNode("Write", "Prompt")
  await click(button("Workflows"))
  assert.deepEqual(names(), ["New workflow", "News", "Other"])
  const [line] = all(".home-line:not(.home-head)")
  assert.ok(/Not saved/.test(line.textContent) && !line.querySelector(".toggle"))
  await click(line.querySelector(".home-open"))
  assert.equal(all("[data-node]").length, 1)
  await click(button("Back"))
  globalThis.confirm = () => false
  await click(button("Discard New workflow"))
  assert.equal(names().length, 3)
  globalThis.confirm = () => true
  await click(button("Discard New workflow"))
  assert.deepEqual(names(), ["News", "Other"])
  // Left with nothing to save: read again, as it may have changed elsewhere.
  await click(button("News"))
  await click(button("Back"))
  server.workflows[0].graph = { nodes: [{ id: "p", type: "prompt", value: "Changed" }], edges: [] }
  await click(button("News"))
  assert.equal(document.querySelector("textarea").value, "Changed")
  await act(async () => root.unmount())
  await mount()
  assert.equal(document.querySelector("textarea").value, "Changed", "what was on the screen opens again")
})

test("the list: ten workflows by page, and when each one ran", async () => {
  const at = new Date(Date.now() - 3 * 86_400_000).toISOString()
  server.home = { workflows: [...Array(23)].map((_, i) => ({ id: 100 + i, name: `W${i + 1}`, enabled: true, next_at: null, runs: i ? [] : ["done"], last_at: i ? null : at, starts: [] })) }
  await mount()
  const names = () => all(".home-line .home-open").map(b => b.textContent), pages = () => all(".home-page").map(b => b.textContent).join(" ")
  assert.deepEqual([names().length, names()[0], pages(), all(".home-last time")[1].textContent], [10, "W1", "1 2 3", "—"])
  assert.match(document.querySelector(".home-last time").textContent, /\d\d:\d\d$/)
  await click(button("Next page"))
  assert.equal(names()[0], "W11")
  await click(button("3"))
  assert.deepEqual([names(), button("Next page").disabled], [["W21", "W22", "W23"], true])
  await click(button("Settings"))
  await click(button("Workflows"))
  assert.equal(names()[0], "W21", "the same page")
  server.home.workflows = server.home.workflows.concat([...Array(60)].map((_, i) => ({ ...server.home.workflows[1], id: 200 + i })))
  await click(button("Settings"))
  await click(button("Workflows"))
  assert.equal(pages(), "1 2 3 4 … 9")
  server.home.workflows = server.home.workflows.slice(0, 4)
  await click(button("Settings"))
  await click(button("Workflows"))
  assert.deepEqual([names().length, pages()], [4, ""], "fewer than before")
})

test("refused: the error is on the node, the workflow stays off", async () => {
  await mount()
  await click(button("News"))
  server.refuse = { PUT: json(422, { detail: { message: "No.", errors: [{ node: "a", text: "Nothing starts it." }] } }) }
  await click(document.querySelector(".toggle"))
  assert.ok(saves()[0].enabled)
  assert.ok(document.querySelector("[data-node=a]").textContent.includes("Nothing starts it."))
  assert.ok(!document.querySelector(".toggle").checked)
})

test("a conflict or an ended session loses nothing", async () => {
  await mount()
  await click(button("News"))
  await type(document.querySelector("textarea"), "to keep")
  server.refuse = { PUT: json(409, { detail: { message: "Saved elsewhere.", errors: [] } }) }
  await click(button("Save"))
  assert.ok(button("Reload"))
  server.refuse = { PUT: json(401, { detail: { message: "Sign in.", errors: [] } }) }
  await click(button("Save"))
  assert.ok(document.body.textContent.includes("Sign in."))
  assert.equal(document.querySelector("textarea").value, "to keep")
})

test("create, run, follow, delete", async () => {
  await mount()
  await click(button("New workflow"))
  await addNode("Write", "Prompt")
  await type(document.querySelector("textarea"), "Go")
  const id = document.querySelector("[data-node]").dataset.node
  server.runs = [{ id: "r", source: id, status: "running", created_at: "2026-12-24T10:00:00Z", steps: [
    { key: id, node_id: id, type: "agent", status: "sent", value: "a1", error: "", url: "https://tool/1" }] }]
  await click(button("Run"))
  const [created, post] = calls.filter(([method]) => method === "PUT" || method === "POST")
  assert.deepEqual(created.slice(0, 2), ["POST", "workflows"])
  assert.equal(created[2].graph.nodes[0].value, "Go") // saved before it leaves
  assert.deepEqual(post, ["POST", "workflows/9/runs", { node: id, output: "" }])
  assert.ok(document.querySelector("a[href='https://tool/1']"))
  await click(all("button.link").find(b => b.textContent === "Review <b>"))
  assert.equal(document.querySelector("[role=dialog] [aria-label=Answer]").textContent, "all good")
  await click(button("Close"))
  assert.ok(!document.querySelector("[role=dialog]"))
  assert.ok(button("Cancel"))
  await click(button("Delete"))
  assert.equal(server.workflows.length, 2)
  assert.ok(button("New workflow"))
})

const choose = async (element, value) => {
  await act(async () => { element.value = value; element.dispatchEvent(new window.Event("change", { bubbles: true })) })
  await settle()
}

const results = () => all("[role=option]").map(o => o.textContent)
const pick = text => click(all("[role=option]").find(o => o.textContent.includes(text)))
const titles = () => all(".node-header .truncate").map(t => t.title)

test("app: choose a signal, filter it with a node, replay it", async () => {
  await mount()
  await click(button("Other"))
  await addRole("Trigger", "news.briefing")
  assert.deepEqual(titles(), ["Trigger: news.briefing"])
  assert.ok(!document.querySelector("[role=option]"))
  await addNode("Flow", "If")
  await choose(document.querySelector("[aria-label=Field]"), "reader")
  await type(document.querySelector("[aria-label=Value]"), "export")
  await click(button("Save"))
  const nodes = saves()[0].graph.nodes
  assert.deepEqual(nodes.map(n => [n.type, n.value, n.params]), [["signal", "news.briefing", {}], ["if", "is", { field: "reader", value: "export" }]])
  assert.ok(button("Save").disabled)
  await click(button("Run"))
  assert.deepEqual(calls.findLast(([method]) => method === "POST")[2], { node: nodes[0].id, output: "" })
})

test("a schema is a table of keys, and keeps what the table does not show", async () => {
  await mount()
  await click(button("Other"))
  await addNode("Write", "Schema")
  const cells = label => all(`.schema-line [aria-label="${label}"]`)
  const saved = async () => { await click(button("Save")); return JSON.parse(saves().at(-1).graph.nodes[0].value) }
  const add = at => click(all("button").filter(b => b.textContent === "+ Key").at(at))
  await add(0)
  await type(cells("Key")[0], "state")
  await choose(cells("Type")[0], "choice")
  await type(cells("Choices")[0], "ok, blocked,")
  assert.equal(cells("Choices")[0].value, "ok, blocked,") // the comma can be typed
  await add(-1)
  await type(cells("Key")[1], "state") // taken
  await type(cells("Key")[1], "tasks")
  await choose(cells("Type")[1], "list")
  await add(0)
  await type(cells("Key")[2], "title")
  await type(cells("Description")[1], "Short")
  const item = { type: "object", properties: { title: { type: "string", description: "Short" } }, required: ["title"], additionalProperties: false }
  assert.deepEqual(await saved(), { type: "object", properties: { state: { type: "string", enum: ["ok", "blocked"] }, tasks: { type: "array", items: item } }, required: ["state", "tasks"], additionalProperties: false })
  await click(button("Paste JSON"))
  await type(document.querySelector("[aria-label=JSON]"), "[1]")
  await click(button("Done"))
  assert.ok(document.querySelector("[role=dialog] .text-error"))
  await type(document.querySelector("[aria-label=JSON]"), JSON.stringify({ type: "object", required: ["n"], properties: { n: { type: "integer", minimum: 1 }, x: { anyOf: [] } } }))
  await click(button("Done"))
  await type(cells("Description")[0], "How many")
  assert.deepEqual(cells("Type").map(s => s.value), ["number", "other"])
  assert.deepEqual(await saved(), { type: "object", required: ["n"], properties: { n: { type: "integer", minimum: 1, description: "How many" }, x: { anyOf: [] } } })
  await click(button("Paste JSON"))
  await type(document.querySelector("[aria-label=JSON]"), '{"a": [{"b": true, "d": "2026-12-28T09:00:00Z"}], "c": 2}')
  await click(button("Done"))
  await click(button("Remove c"))
  assert.deepEqual((await saved()).properties, { a: { type: "array", items: { type: "object", properties: { b: { type: "boolean" }, d: { type: "string", format: "date-time" } }, required: ["b", "d"], additionalProperties: false } } })
})

test("a prompt can be shared, and is edited for all its workflows", async () => {
  await mount()
  await click(button("Other"))
  await addNode("Write", "Prompt")
  await type(document.querySelector("textarea[aria-label=Prompt]"), "Find the cause")
  await click(button("Shared prompt"))
  await pick("Share this prompt…")
  await type(document.querySelector("[aria-label='Name of the prompt']"), "repair")
  await act(async () => document.querySelector(".planner-node form").requestSubmit())
  await settle()
  assert.deepEqual(calls.find(([method, path]) => method === "PUT" && path === "prompts/repair")[2], { content: "Find the cause", version: 0 })
  assert.equal(button("Shared prompt").textContent, "repair")
  assert.ok(document.querySelector("textarea[aria-label=Prompt]").readOnly, "it is edited for all, in its window")
  await click(button("Save"))
  assert.deepEqual(saves().at(-1).graph.nodes[0].params, { prompt: "repair" })
  await click(button("Edit"))
  await type(document.querySelector("[role=dialog] textarea"), "Find the cause, then repair")
  await click(all("[role=dialog] button").find(b => b.textContent === "Save"))
  await settle()
  assert.ok(!document.querySelector("[role=dialog]"))
  assert.equal(document.querySelector("textarea[aria-label=Prompt]").value, "Find the cause, then repair")
  assert.ok(button("Save").disabled, "the server has saved the workflow too")
  await click(button("Shared prompt"))
  await pick("Not shared")
  assert.ok(!document.querySelector("textarea[aria-label=Prompt]").readOnly)
})

test("a schema can be shared, and is edited for all its workflows", async () => {
  const text = keys => JSON.stringify({ type: "object", properties: Object.fromEntries(keys.map(k => [k, { type: "string" }])), required: keys, additionalProperties: false })
  await mount()
  await click(button("Other"))
  await addNode("Write", "Schema")
  await click(all("button").find(b => b.textContent === "+ Key"))
  await type(document.querySelector("[aria-label=Key]"), "end")
  await click(button("Shared schema"))
  await pick("Share this schema…")
  await type(document.querySelector("[aria-label='Name of the schema']"), "plan")
  await act(async () => document.querySelector(".planner-node form").requestSubmit())
  await settle()
  assert.deepEqual(calls.find(([method, path]) => method === "PUT" && path === "schemas/plan")[2], { content: text(["end"]), version: 0 })
  assert.equal(button("Shared schema").textContent, "plan")
  assert.ok(!document.querySelector(".schema-line"))
  await click(button("Save"))
  const [node] = saves().at(-1).graph.nodes, { id } = server.workflows.find(w => w.name === "Other")
  assert.deepEqual(node.params, { schema: "plan" })
  server.effects = [{ id, name: "Other", version: 7, nodes: { [node.id]: { value: text(["end_date"]) } }, renamed: ["end_date"], broken: [] }]
  await click(button("Edit"))
  await type(document.querySelector("[role=dialog] [aria-label=Key]"), "end_date")
  await act(() => new Promise(resolve => setTimeout(resolve, 350)))
  assert.deepEqual(all("[role=dialog] [aria-expanded=false]").map(b => b.getAttribute("aria-label")), ["Workflows that use it: 1", "Keys renamed in: 1"])
  await click(button("Keys renamed in: 1"))
  assert.match(document.querySelector("[role=dialog]").textContent, /Other \(end_date\)/)
  await click(all("[role=dialog] button").find(b => b.textContent === "Save"))
  await settle()
  assert.ok(!document.querySelector("[role=dialog]"))
  assert.deepEqual(calls.findLast(([method, path]) => method === "PUT" && path === "schemas/plan")[2], { content: text(["end_date"]), version: 1, renamed: [{ path: ["end"], name: "end_date" }] })
  assert.ok(button("Save").disabled) // the server has saved the workflow too
  await click(button("Shared schema"))
  await pick("Not shared") // a copy of its own
  assert.equal(document.querySelector(".schema-line [aria-label=Key]").value, "end_date")
  await click(button("Save"))
  assert.deepEqual([saves().at(-1).version, saves().at(-1).graph.nodes[0].params], [7, {}])
})

test("what the applications send comes after what Tisserin does itself", async () => {
  await mount()
  await click(button("Other"))
  await addNode("Connect", "Trigger")
  assert.deepEqual([all(".search-group").at(-1).textContent, results().at(-1)], ["Sent by your apps", "news.briefing"])
  await pick("news.briefing")
  assert.deepEqual([button("Choose").textContent, button("Choose").title], ["news.briefing", "signals.news.briefing"])
})

test("what a node is can change: its cables follow when they fit", async () => {
  await mount()
  await click(button("Other"))
  await addNode("Connect", "Actionable")
  assert.deepEqual([titles(), all(".search-group").map(g => g.textContent)], [["Actionable"], ["Web", "Grafana", "Your apps", "Database", "Agents (deprecated)"]])
  await click(button("Save"))
  assert.equal(saves()[0].graph.nodes[0].type, "actionable", "a draft can be saved")
  await pick("Review")
  await click(button("Choose"))
  await pick("Recent items")
  await type(document.querySelector("[aria-label=Days]"), "3")
  await click(button("Choose"))
  await pick("Recent items")
  await click(button("Save"))
  assert.deepEqual(saves()[1].graph.nodes.map(n => [n.type, n.value, n.params]), [["action", "news.recent-items", { days: "3" }]], "chosen again: nothing is lost")

  const nodes = ["alert", "prompt", "agent"].map(type => ({ id: type, type, data: { value: "", params: {} } }))
  const cables = [cableOf({ source: "alert", sourceHandle: "firing", target: "agent" }), cableOf({ source: "alert", sourceHandle: "resolved", target: "agent" }), cableOf({ source: "prompt", target: "agent" })]
  const ids = (...change) => become(...change, nodes, cables).edges.map(e => e.id)
  assert.deepEqual(ids("alert", "cron", "0 9 * * *"), ["alert:>agent@", "prompt:>agent@"])
  assert.deepEqual(ids("alert", "event", ""), ["alert:start>agent@", "prompt:>agent@"])
  assert.equal(ids("agent", "action", "news.recent-items").length, 3)
})

test("the address of a signal is copied", async () => {
  await mount()
  await click(button("Other"))
  await addRole("Trigger", "news.briefing")
  let copied
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: { clipboard: { writeText: async text => { copied = text } } } })
  await click(button("Address"))
  assert.equal(copied, "https://tisserin.example/api/signals/news.briefing")
  assert.ok(button("Copied"))
})

test("export, then import", async () => {
  await mount()
  await click(button("News"))
  let file
  URL.createObjectURL = blob => { file = blob; return "blob:x" }
  URL.revokeObjectURL = () => {}
  await click(button("Export"))
  const text = await file.text()
  assert.equal(JSON.parse(text).name, "News")
  await click(button("Workflows"))
  const load = async content => {
    const input = document.querySelector("input[type=file]")
    Object.defineProperty(input, "files", { configurable: true, value: [{ text: async () => content }] })
    await act(async () => input.dispatchEvent(new window.Event("change", { bubbles: true })))
    await settle()
  }
  await load("{}")
  assert.match(document.querySelector("[role=alert]").textContent, /not a Tisserin workflow/)
  await load(text)
  const [, , sent] = calls.findLast(([method]) => method === "POST")
  assert.deepEqual([sent.name, sent.graph.nodes.length, sent.graph.edges.length], ["News", 3, 1])
  assert.ok(button("Save"))
})

test("menu: families, search with the keyboard, closing", async () => {
  await mount()
  await click(button("Other"))
  await press("A", { shiftKey: true })
  assert.deepEqual(all(".add-menu section").map(b => b.getAttribute("aria-label")), ["Connect", "Write", "Flow", "Values", "Text"])
  assert.deepEqual(all(".add-menu [aria-label=Connect] .truncate").map(b => b.textContent), ["Trigger", "Source", "Actionable"])
  const search = document.querySelector("[aria-label='Search for a node']")
  await type(search, "agénts")
  await act(async () => search.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true })))
  await settle()
  assert.ok(!document.querySelector("[role=menu]"))
  assert.deepEqual(titles(), ["Actionable: Review <b>"], "already chosen")
  await rightClick()
  await act(async () => document.querySelector("[aria-label='Search for a node']").dispatchEvent(
    new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true })))
  assert.ok(!document.querySelector("[role=menu]"))
})

test("action: the app is chosen in the menu, the action in the node", async () => {
  await mount()
  await click(button("Other"))
  await addRole("Actionable", "Recent items")
  await type(document.querySelector("[aria-label=Days]"), "3")
  await click(button("Save"))
  const [node] = saves()[0].graph.nodes
  assert.deepEqual([node.type, node.value, node.params], ["action", "news.recent-items", { days: "3" }])
})

test("a plug-in: its own fields, boxes to check, a cable to a field", async () => {
  await mount()
  await click(button("Other"))
  await addRole("Actionable", "New ticket")
  assert.deepEqual(titles(), ["Actionable: New ticket"])
  const boxes = all(".choices input")
  await click(boxes[1])
  await click(boxes[0])
  await choose(document.querySelector("[aria-label=Level]"), "high")
  assert.equal(document.querySelector("[aria-label=Title]").placeholder, "First line of the text")
  await type(document.querySelector("[aria-label=Title]"), "Hello")
  await click(button("Save"))
  const [node] = saves()[0].graph.nodes
  assert.deepEqual([node.value, node.params], ["plugin.tickets", { team: "ops,dev", level: "high", title: "Hello" }])
  await addNode("Write", "Prompt")
  await link(all(".react-flow__handle.source").at(-1), document.querySelector("[data-handleid='set.title']"))
  assert.ok(!document.querySelector("[aria-label=Title]"), "brought by the cable")
  await click(button("Save"))
  assert.deepEqual(saves().at(-1).graph.edges.map(e => e.input), ["set.title"])
  await click(button("Choose"))
  await pick("Review")
  await click(button("Save"))
  assert.deepEqual(saves().at(-1).graph.edges, [], "the field is gone")
})

test("union: waiting is a box, checked at first; collapsing keeps the sockets", async () => {
  await mount()
  await click(button("Other"))
  await addNode("Flow", "Union")
  const box = document.querySelector(".planner-node [type=checkbox]")
  assert.ok(box.checked)
  await click(box)
  await click(button("Collapse this node"))
  assert.ok(!document.querySelector(".planner-node [type=checkbox]"))
  assert.deepEqual(all(".react-flow__handle.target").map(h => h.dataset.handleid), ["trigger", "aggregate"])
  await click(button("Save"))
  const [node] = saves()[0].graph.nodes
  assert.deepEqual([node.wait, saves()[0].layout[node.id].collapsed], [false, true])
})

const link = async (from, to) => {
  await click(from)
  document.elementFromPoint = () => to
  await click(to)
  document.elementFromPoint = () => null
}

test("to json: pairs typed, or brought by a cable", async () => {
  await mount()
  await click(button("Other"))
  await addNode("Values", "To JSON")
  assert.deepEqual(titles(), ["To JSON"])
  await click(button("Add a key"))
  await click(button("Add a key"))
  const fields = name => all(`[data-node] input[aria-label=${name}]`)
  await type(fields("Key")[0], "client")
  await type(fields("Key")[2], "status")
  await type(fields("Value")[2], "new")
  await addNode("Write", "Prompt")
  const socket = name => document.querySelector(`[data-handleid=${name}]`)
  await link(all(".react-flow__handle.source").at(-1), socket("value2"))
  assert.equal(fields("Value").length, 2, "brought by the cable")
  await addNode("Write", "JSON")
  await link(all(".react-flow__handle.source").at(-1), socket("value2")) // taken
  await link(all(".react-flow__handle.source").at(-1), socket("key1"))
  await click(button("Save"))
  let { nodes: [node], edges } = saves()[0].graph
  assert.deepEqual([node.type, node.value, node.params], ["tojson", "1,2,3", { key1: "client", key3: "status", value3: "new" }])
  assert.deepEqual(edges.map(e => e.input), ["value2", "key1"])
  await click(all("[aria-label='Remove this key']")[1])
  await click(button("Save"));
  ({ nodes: [node], edges } = saves()[1].graph)
  assert.deepEqual([node.value, edges.map(e => e.input)], ["1,3", ["key1"]], "its cables go with it")
})

test("key value: the value is only asked to set", async () => {
  await mount()
  await click(button("Other"))
  await addNode("Values", "Key Value")
  assert.deepEqual(titles(), ["Key Value: Get"])
  assert.ok(!document.querySelector("[data-node] input[aria-label=Value]"))
  await choose(document.querySelector("[aria-label=Operation]"), "set")
  await type(document.querySelector("[data-node] input[aria-label=Key]"), "client.name")
  await addNode("Write", "Prompt")
  await link(all(".react-flow__handle.source").at(-1), document.querySelector("[data-handleid=value]"))
  await click(button("Save"))
  const { nodes: [node], edges } = saves()[0].graph
  assert.deepEqual([node.type, node.value, node.params, edges[0].input], ["keyvalue", "set", { key: "client.name" }, "value"])
  await choose(document.querySelector("[aria-label=Operation]"), "remove")
  await click(button("Save"))
  assert.deepEqual(saves()[1].graph.edges, [])
})

test("bool: a trigger and a data, nothing to set", async () => {
  await mount()
  await click(button("Other"))
  await addNode("Write", "Prompt")
  await addNode("Values", "Bool")
  assert.deepEqual(titles(), ["Prompt", "Bool"])
  await link(all(".react-flow__handle.source")[0], all("[data-handleid=value]").at(-1))
  await click(button("Save"))
  const { nodes, edges } = saves()[0].graph
  assert.deepEqual([nodes[1].type, nodes[1].value], ["bool", ""])
  assert.deepEqual(edges.map(e => [e.target, e.input]), [[nodes[1].id, "value"]])
})

test("a button starts the workflow; a text and an integer are typed", async () => {
  await mount()
  await click(button("Other"))
  await addRole("Trigger", "Button")
  await addNode("Write", "Text")
  await addNode("Values", "Integer")
  assert.deepEqual(titles(), ["Trigger: Button", "Text", "Integer"])
  await type(document.querySelector("[aria-label=Integer]"), "7")
  await click(button("Save"))
  assert.deepEqual(saves()[0].graph.nodes.map(n => [n.type, n.value]), [["button", ""], ["text", ""], ["integer", "7"]])
  assert.ok([...document.querySelectorAll("[data-node] button")].some(b => b.textContent === "Trigger"))
})

test("if and math: two sides, a value typed or brought", async () => {
  await mount()
  await click(button("Other"))
  await addNode("Values", "Math")
  assert.deepEqual(titles(), ["Math: Add"])
  await choose(document.querySelector("[aria-label=Operation]"), "round")
  await type(document.querySelector("[aria-label=Decimals]"), "2")
  await addNode("Flow", "If")
  assert.deepEqual(titles(), ["Math: Round", "If"])
  assert.ok(!document.querySelector("[aria-label=Field]"), "nothing starts it yet")
  assert.deepEqual(all("[data-node]").at(-1).querySelectorAll(".source").length, 2)
  await choose(document.querySelector("[aria-label=Condition]"), "less")
  await addNode("Write", "Prompt")
  await link(all(".react-flow__handle.source").at(-1), all("[data-handleid=value]").at(-1))
  await click(button("Save"))
  const { nodes, edges } = saves()[0].graph
  assert.deepEqual(nodes.slice(0, 2).map(n => [n.type, n.value, n.params]), [["math", "round", { value: "2" }], ["if", "less", {}]])
  assert.deepEqual(edges.map(e => [e.target, e.input]), [[nodes[1].id, "value"]])
  await choose(document.querySelector("[aria-label=Condition]"), "empty")
  await click(button("Save"))
  assert.deepEqual(saves()[1].graph.edges, [])
})

test("preview: what went through in the last run", async () => {
  assert.equal(pretty('{"a":[1.10,{"b":"x, {y}"}],"c":[],"d":12345678901234567890}'), '{\n  "a": [\n    1.10,\n    {\n      "b": "x, {y}"\n    }\n  ],\n  "c": [],\n  "d": 12345678901234567890\n}')
  assert.deepEqual(["1.10", "a: b", '"x"', "{no"].map(pretty), ["1.10", "a: b", '"x"', "{no"])
  await mount()
  await click(button("Other"))
  await addNode("Flow", "Preview")
  assert.match(document.querySelector("[data-node]").textContent, /Not run yet/)
  const id = document.querySelector("[data-node]").dataset.node
  const run = steps => [{ id: "r", source: "x", status: "done", created_at: "2026-12-24T10:00:00Z", steps }]
  server.runs = run([{ key: id, node_id: id, type: "preview", status: "done", value: "", error: "", url: "" }])
  await click(button("Workflows"))
  await click(button("Other"))
  assert.equal(document.querySelector("pre[aria-label=Preview]").textContent, "all good")
  await click(button("Enlarge"))
  assert.equal(document.querySelector("[role=dialog] pre").textContent, "all good")
  await click(button("Close"))
  // A run that could not come here does not hide the last result.
  server.runs = [{ ...run([])[0], id: "r2" }, ...server.runs]
  await click(button("Workflows"))
  await click(button("Other"))
  assert.equal(document.querySelector("pre[aria-label=Preview]").textContent, "all good")
  server.runs = [{ ...server.runs[0], source: id }, server.runs[1]]
  await click(button("Workflows"))
  await click(button("Other"))
  assert.match(document.querySelector("pre[aria-label=Preview]").textContent, /Nothing came here/)
})

test("what failed is written on the node, and in the preview after it", async () => {
  server.workflows[0].graph = { nodes: [...GRAPH.nodes, { id: "v", type: "preview", value: "" }], edges: [...GRAPH.edges, { source: "p", target: "a" }, { source: "a", target: "v" }] }
  server.runs = [{ id: "r", source: "c", status: "failed", created_at: "2026-12-24T10:00:00Z", steps: [{ key: "a", node_id: "a", type: "agent", status: "failed", value: "a1", error: "POST: Missing: agent", url: "" }] }]
  await mount()
  await click(button("News"))
  assert.equal(document.querySelector("[data-node=a] .node-error").textContent, "POST: Missing: agent")
  assert.equal(all(".node-error").length, 1)
  const shown = document.querySelector("pre[aria-label=Preview]")
  assert.ok(shown.textContent === "POST: Missing: agent" && shown.classList.contains("text-error"))
})

test("a node whose tool cannot be reached says why while it is asked again", async () => {
  server.workflows[0].graph = GRAPH
  server.runs = [{ id: "r", source: "c", status: "running", created_at: "2026-12-24T10:00:00Z", steps: [{ key: "a", node_id: "a", type: "agent", status: "queued", value: "a1", error: "", retrying: "Connection refused", url: "" }] }]
  await mount()
  await click(button("News"))
  assert.deepEqual(all(".node-error").map(e => [e.textContent, e.classList.contains("is-retrying")]), [["Trying again: Connection refused", true]])
})

test("a run stops at a collect that waits, and leaves from it", () => {
  const nodes = value => [["c", "cron", ""], ["k", "collect", value], ["p", "preview", ""]].map(([id, type, value]) => ({ id, type, data: { value } }))
  const edges = [cableOf({ source: "c", target: "k", targetHandle: "now" }), cableOf({ source: "k", target: "p" })]
  assert.deepEqual(["c", "k", "gone"].map(id => reach(id, nodes("trigger"), edges).nodes.has("p")), [false, true, false])
  assert.ok(reach("c", nodes("items"), edges).cables.has(edges[1].id))
})

const box = (id, x, y) => ({ id, x, y, width: 288, height: 200 })
const wire = (id, a, b, from = a.id) => ({ id, from, x1: a.x + 288, y1: a.y + 40, x2: b.x, y2: b.y + 120 })

test("cables go around the nodes, each on its own line", () => {
  const boxes = [box("a", 0, 0), box("b", 400, 0), box("c", 800, 0), box("d", 400, 320)]
  const [a, b, c, d] = boxes, cables = [wire("ab", a, b), wire("bc", b, c), { ...wire("ac", a, c), y2: 170 }, wire("cd", c, d), { ...wire("db", d, b), y2: 170 }]
  const ways = routes(boxes, cables)
  for (const cable of cables) {
    const way = ways[cable.id]
    assert.deepEqual([way[0], way.at(-1)], [[cable.x1, cable.y1], [cable.x2, cable.y2]])
    for (let i = 1; i < way.length; i++) {
      const [[x, y], [u, v]] = [way[i - 1], way[i]]
      assert.ok(x === u || y === v, "right angles")
      assert.ok(!boxes.some(b => Math.max(x, u) > b.x && Math.min(x, u) < b.x + b.width && Math.max(y, v) > b.y && Math.min(y, v) < b.y + b.height), `${cable.id} behind a node`)
      for (const other of cables.filter(o => o.from !== cable.from)) for (let k = 1; k < ways[other.id].length; k++) {
        const [p, q] = [ways[other.id][k - 1], ways[other.id][k]], axis = y === v ? 0 : 1
        if (p[1 - axis] === q[1 - axis] && p[1 - axis] === way[i][1 - axis])
          assert.ok(Math.min(Math.max(p[axis], q[axis]), Math.max(way[i - 1][axis], way[i][axis])) <= Math.max(Math.min(p[axis], q[axis]), Math.min(way[i - 1][axis], way[i][axis])), `${cable.id} on ${other.id}`)
      }
    }
  }
  // A node dragged away only changes the cables it holds, or stands on.
  const moved = boxes.map(b => b.id === "d" ? { ...b, y: 700 } : b), again = [cables[0], cables[1], cables[2], wire("cd", c, moved[3]), { ...wire("db", moved[3], b), y2: 170 }]
  assert.deepEqual(Object.keys(unmoved({ ways, boxes }, moved, again)), ["ab", "bc", "ac"])
  assert.equal(routes(moved, again, unmoved({ ways, boxes }, moved, again)).ac, ways.ac)
})

test("many cables leave the same socket", () => { // from the fifth, their way was looked for without end
  const from = box("a", 0, 0), boxes = [from, ...Array.from({ length: 12 }, (_, i) => box(`b${i}`, 500 + i % 2 * 400, i * 260))]
  const cables = boxes.slice(1).map(b => wire(`a${b.id}`, from, b)), ways = routes(boxes, cables)
  for (const { id, x2, y2 } of cables) assert.deepEqual(ways[id].at(-1), [x2, y2])
})

test("HTTP: each field has its socket, and each {{name}} adds one", async () => {
  await mount()
  await click(button("Other"))
  await addRole("Actionable", "HTTP")
  const sockets = () => all(".react-flow__handle.target").map(h => h.dataset.handleid ?? "")
  assert.deepEqual(sockets(), ["", "url", "read"])
  const method = document.querySelector("select[aria-label=Method]")
  await act(async () => { method.value = "POST"; method.dispatchEvent(new window.Event("change", { bubbles: true })) })
  await settle()
  await click(button("+ Header"))
  await type(document.querySelector("textarea[aria-label=Body]"), '{"id": "{{id}}", "agent": "{{agent}}", "n": {{n=1}}}')
  await settle()
  assert.deepEqual(sockets(), ["", "url", "value1", "body", "name.agent", "name.n", "read"])
  await type(document.querySelector("input[aria-label=Agent]"), "dev")
  await settle()
  assert.equal(document.querySelector("input[aria-label=Agent]").value, "dev")
  await click(button("Remove this header"))
  assert.deepEqual(sockets(), ["", "url", "body", "name.agent", "name.n", "read"])
})

test("HTTP: a cable takes the place of a field, and of the names written in it", () => {
  const data = { value: "POST", params: { url: "https://x/{{a}}", body: "{{b}}", header2: "X", value2: "{{a}}" } }
  assert.deepEqual(Object.keys(inputsOf({ type: "http", data })), ["", "url", "value2", "body", "name.a", "name.b", "read"])
  assert.deepEqual(holesOf(data, name => name === "body"), ["a"])
  assert.deepEqual(Object.keys(inputsOf({ type: "http", data: { ...data, value: "GET" } })), ["", "url", "value2", "name.a", "read"])
})

test("tidy up: from left to right, and back with Ctrl+Z", async () => {
  await mount()
  await click(button("Other"))
  await addNode("Flow", "Preview")
  await addNode("Flow", "Collect")
  await addNode("Values", "Math")
  const places = async () => { await click(button("Save")); return Object.values(saves().at(-1).layout).map(({ x, y }) => [x, y]) }
  const before = await places()
  await click(button("Tidy up"))
  const after = await places()
  assert.notDeepEqual(after, before)
  assert.equal(new Set(after.map(String)).size, 3)
  await act(async () => window.dispatchEvent(new window.KeyboardEvent("keydown", { key: "z", ctrlKey: true, cancelable: true })))
  assert.deepEqual(await places(), before)
  const nodes = ["c", "m", "s", "k", "p"].map(id => ({ id })), edges = ["c>m", "m>s", "s>k", "m>k", "p>k"].map(e => ({ source: e[0], target: e[2] }))
  const found = arrange(nodes, edges)
  assert.deepEqual(["c", "m", "s", "k"].map(id => found[id].x), [0, 400, 800, 1200])
  assert.equal(found.p.x, 800, "next to what it serves")
  assert.ok(found.p.y >= found.s.y + 220)
})

test("everything done to the graph can be undone, and done again", async () => {
  await mount()
  await click(button("News"))
  const nodes = () => all("[data-node]").length, cables = () => all(".react-flow__edge").length
  const key = (name, options = {}) => press(name, { ctrlKey: true, ...options })
  assert.ok(button("Undo").disabled && button("Redo").disabled)
  const [first, linked] = [nodes(), cables()]
  await click(document.querySelector("[data-node=p] [aria-label='Delete this node']"))
  assert.deepEqual([nodes(), cables()], [first - 1, 0])
  await key("z")
  assert.deepEqual([nodes(), cables()], [first, linked], "with its cables, in one go")
  assert.ok(button("Save").disabled, "back to what was saved")
  await key("z", { shiftKey: true })
  assert.equal(nodes(), first - 1)
  await click(button("Undo"))
  await addNode("Values", "Math")
  assert.ok(button("Redo").disabled, "a new edit closes the other way")
  const text = document.querySelector("[data-node=p] textarea")
  for (const value of ["G", "Go", "Go!"]) await type(text, value)
  await key("z")
  assert.equal(document.querySelector("[data-node=p] textarea").value, "Hello", "a text typed at once is one edit")
  await key("y")
  assert.equal(document.querySelector("[data-node=p] textarea").value, "Go!")
  await key("z"), await key("z"), await key("z")
  assert.equal(nodes(), first)
  assert.ok(button("Undo").disabled)
})

test("saving does not close the way back", async () => {
  await mount()
  await click(button("News"))
  await click(document.querySelector("[data-node=p] [aria-label='Delete this node']"))
  await click(button("Save"))
  await press("z", { ctrlKey: true })
  assert.ok(document.querySelector("[data-node=p]") && !button("Save").disabled)
  await click(button("Save"))
  assert.equal(saves().at(-1).graph.nodes.length, 3)
})

test("a drag is one edit, with the cable it was dropped on", () => {
  const data = {}, at = (x, dragging) => ({ nodes: [{ id: "a", type: "preview", data, position: { x, y: 0 }, dragging }], edges: [] })
  let tab = at(0, false)
  for (const [x, time] of [[5, 1000], [9, 1010], [30, 9000]]) tab = remember(tab, { ...tab, ...at(x, true) }, false, time)
  tab = remember(tab, { ...tab, edges: [cableOf({ source: "a", target: "a" })] }, true, 9001)
  assert.equal(tab.past.length, 1)
  tab = undo(tab)
  assert.deepEqual([tab.nodes[0].position.x, tab.edges.length], [0, 0])
  assert.deepEqual([redo(tab).nodes[0].position.x, redo(tab).edges.length], [30, 1])
})

test("a cable says how many times it was used in the last run that could reach it", async () => {
  server.workflows[0].graph = { nodes: [{ id: "f", type: "foreach", value: "100" }, { id: "s", type: "split", value: "last", params: { separator: ":" } }, { id: "k", type: "collect", value: "trigger" }, { id: "p", type: "preview" }],
    edges: [{ source: "f", target: "s" }, { source: "s", target: "k" }, { source: "k", target: "p" }] }
  const run = (id, source, passed) => ({ id, source, passed, status: "done", created_at: "2026-12-24T10:00:00Z", steps: [] })
  server.runs = [run("r2", "k", { "k:": 1 }), run("r1", "f", { "f:": 15, "s:": 14, "k:": 14 })]
  await mount()
  await click(button(server.workflows[0].name))
  await act(async () => new Promise(done => setTimeout(done, 50)))
  assert.deepEqual(all(".cable-count").map(c => c.textContent), ["×15", "×14"])
})

test("a node in a loop says how far it is, and its steps are listed on demand", async () => {
  server.workflows[0].graph = { nodes: [{ id: "f", type: "foreach", value: "" }, { id: "a", type: "agent", value: "a1" }, { id: "b", type: "agent", value: "a1" }], edges: [{ source: "f", target: "a" }, { source: "f", target: "b" }] }
  const step = (key, status, count, node_id = "a") => ({ key, node_id, type: "agent", value: "a1", status, count, error: "", url: "" })
  server.runs = [{ id: "r", source: "f", status: "running", created_at: "2026-12-24T10:00:00Z", passed: {}, steps: [
    step("a~1", "done", 1338), step("a~2", "failed", 2), step("a~3", "sent", 4), step("a~4", "queued", 656), step("b", "queued", 1, "b")] }]
  await mount()
  await click(button(server.workflows[0].name))
  const shown = id => document.querySelector(`[data-node=${id}]`)
  assert.equal(shown("a").querySelector(".badge").textContent, "Running")
  assert.equal(shown("a").querySelector(".node-progress").textContent, "1,340 of 2,0002 failed656 queued")
  assert.equal(shown("b").querySelector(".badge").textContent, "Queued")
  assert.ok(!shown("b").querySelector(".node-progress"))
  assert.equal(document.querySelector(".line-progress").textContent, "1,340 / 2,0002 failed")
  await click(button("Retry"))
  assert.deepEqual(calls.find(([method, path]) => method === "POST" && path.endsWith("/retry")), ["POST", "runs/r/retry", { node: "a" }])
  assert.equal(all("td button.link").length, 2)
  await click(document.querySelector("td button.link"))
  assert.deepEqual(all("td button.link").map(b => b.textContent).slice(1, 5), ["1", "2", "3", "4"])
})

test("collect: a trigger has its own input, which goes with it", async () => {
  await mount()
  await click(button("Other"))
  await addNode("Flow", "Collect")
  const inputs = () => all(".react-flow__handle.target").map(h => h.dataset.handleid ?? "")
  assert.equal(inputs().length, 1)
  await choose(document.querySelector("[aria-label='Wait for']"), "trigger")
  assert.deepEqual([inputs().at(-1), document.querySelector("[aria-label=Format]").value], ["now", "text"])
  const nodes = [["c", "cron", "0 9 * * *"], ["k", "collect", "trigger"]].map(([id, type, value]) => ({ id, type, data: { value } }))
  const cable = cableOf({ source: "c", target: "k", targetHandle: "now" })
  assert.ok(canConnect(cable, nodes, []))
  assert.equal(cableKind(cable, nodes, [cable]), "trigger")
  await addNode("Flow", "If")
  assert.deepEqual(all("[aria-label=Condition] optgroup").map(g => [g.label, g.children.length]), [["Compare", 6], ["Type", 6], ["Empty", 2]])
})

test("text: a separator typed or brought, a number only when it is asked", async () => {
  await mount()
  await click(button("Other"))
  await addNode("Text", "Split")
  assert.deepEqual([titles(), !!document.querySelector("[aria-label=Number]")], [["Split"], false])
  await type(document.querySelector("[aria-label=Separator]"), ";")
  await choose(document.querySelector("[aria-label=Keep]"), "number")
  await type(document.querySelector("[aria-label=Number]"), "2")
  await addNode("Text", "Count")
  await type(document.querySelector("[aria-label=Find]"), " ")
  await click(document.querySelector("[type=checkbox].checkbox"))
  await click(button("Save"))
  assert.deepEqual(saves()[0].graph.nodes.map(n => [n.type, n.value, n.params]), [["split", "number", { separator: ";", number: "2" }], ["count", "case", { find: " " }]])
})

test("a clicked cable shows a cross, which removes it", async () => {
  await mount()
  await click(button("News"))
  assert.ok(!button("Delete this cable"))
  await act(async () => document.querySelector(".react-flow__edge").dispatchEvent(new window.MouseEvent("click", { bubbles: true })))
  await settle()
  await click(button("Delete this cable"))
  await click(button("Save"))
  assert.deepEqual([saves()[0].graph.edges, saves()[0].graph.nodes.length], [[], 3])
})

test("a node put on a cable goes between its two ends", async () => {
  const node = (id, type, value = "") => ({ id, type, data: { value }, position: { x: 0, y: 0 } })
  const nodes = [node("s", "signal"), node("a", "agent"), node("i", "if", "is"), node("m", "math", "add"), node("c", "cron"), node("p", "prompt")]
  const edge = cableOf({ source: "s", target: "a" })
  const put = (id, ...more) => through(edge, nodes.find(n => n.id === id), nodes, [edge, ...more])?.map(e => e.id)
  assert.deepEqual(put("m"), ["s:>m@", "m:>a@"])
  assert.deepEqual(put("i"), ["s:>i@", "i:true>a@"])
  assert.deepEqual(put("m", cableOf({ source: "p", target: "m", targetHandle: "value" })), ["p:>m@value", "s:>m@", "m:>a@"])
  assert.equal(put("c"), undefined, "nothing goes into it")
  assert.equal(put("a"), undefined, "its own cable")
  assert.equal(put("m", cableOf({ source: "m", target: "p" })), undefined, "already linked")

  await mount()
  await click(button("News"))
  const prototype = Object.getPrototypeOf(document.createElementNS("http://www.w3.org/2000/svg", "path"))
  prototype.getTotalLength = () => 10
  prototype.getPointAtLength = () => ({ x: 720, y: 110 })
  await rightClick()
  await click(all(".add-menu [aria-label=Text] button").find(b => b.textContent === "Strip"))
  const strip = all("[data-node]").at(-1), id = strip.dataset.node
  const send = (target, name, x, y) => act(async () => target.dispatchEvent(new window.MouseEvent(name, { bubbles: true, cancelable: true, view: window, button: 0, clientX: x, clientY: y })))
  const { x, y } = fromTransform(strip.closest(".react-flow__node"))
  await send(strip.querySelector(".truncate"), "mousedown", 0, 0)
  await send(window, "mousemove", 10, 10)
  await send(window, "mousemove", 720 - 140 - x, 110 - 75 - y)
  await send(window, "mouseup", 720 - 140 - x, 110 - 75 - y)
  await settle()
  await click(button("Save"))
  assert.deepEqual(saves()[0].graph.edges.map(e => [e.source, e.target]), [["c", id], [id, "p"]])
})
const fromTransform = element => { const [, x, y] = element.style.transform.match(/(-?[\d.]+)px, ?(-?[\d.]+)px/); return { x: +x, y: +y } }

test("duplicate the selection", async () => {
  await mount()
  await click(button("Other"))
  await addNode("Write", "JSON")
  await press("D", { shiftKey: true })
  assert.equal(all("[data-node]").length, 2)
})

test("cron: usual rhythms need no expression, others stay as they are", async () => {
  for (const expression of ["*/15 * * * *", "30 * * * *", "0 */6 * * *", "0 9 * * *", "0 11 */2 * *", "5 8 * * 1,2,3,4,5", "0 9 1 * *"])
    assert.equal(buildCron(parseCron(expression)), expression)
  assert.deepEqual(parseCron("0 6 1/7 * *"), { mode: "days", step: 7, minute: 0, hour: 6 })
  assert.deepEqual(parseCron("0 9 * * 5-7").days, [0, 5, 6])
  for (const expression of ["", "0 9,12 * * *", "0 9 1 1 *", "0 9 1 * 1", "61 9 * * *", "*/7 * * * *", "0 9 * * lun"])
    assert.equal(parseCron(expression).mode, "custom", expression)
  assert.match(morning({ weekday: 1 }), /^\d{4}-\d\d-\d\dT09:00$/)
  assert.equal(new Date(morning({ weekday: 1 })).getDay(), 1)

  await mount()
  await click(button("Other"))
  await addRole("Trigger", "Every day")
  const value = async () => { await click(button("Save")); return saves().at(-1).graph.nodes[0].value }
  assert.equal(await value(), "0 9 * * *")
  await choose(document.querySelector("[aria-label=Rhythm]"), "week")
  await click(button("Wednesday"))
  await choose(document.querySelector("[aria-label=Hour]"), "7")
  await choose(document.querySelector("[aria-label=Minute]"), "30")
  assert.equal(await value(), "30 7 * * 1,2,4,5")
  await choose(document.querySelector("[aria-label=Rhythm]"), "custom")
  await type(document.querySelector("[aria-label='Cron expression']"), "0 9,12 * * *")
  assert.equal(await value(), "0 9,12 * * *")
})

test("date: day, time and shortcuts", async () => {
  await mount()
  await click(button("Other"))
  await addRole("Trigger", "On a date")
  await type(document.querySelector("[aria-label=Day]"), "2027-03-04")
  await choose(document.querySelector("[aria-label=Hour]"), "18")
  await click(button("Save"))
  assert.equal(saves()[0].graph.nodes[0].value, "2027-03-04T18:00")
  await click(button("Monday"))
  await click(button("Save"))
  assert.equal(saves()[1].graph.nodes[0].value, morning({ weekday: 1 }))
})

test("a text opens in a window, and stays the same on both sides", async () => {
  await mount()
  await click(button("News"))
  await click(button("Enlarge"))
  await type(document.querySelector("[aria-label='Prompt, enlarged']"), "Longer")
  await click(button("Done"))
  assert.equal(document.querySelector("textarea").value, "Longer")
})

test("alert: the node becomes the one that is found", async () => {
  await mount()
  await click(button("Other"))
  await addRole("Trigger", "Alert")
  assert.deepEqual(all(".react-flow__handle.source").map(h => h.dataset.handleid), ["firing", "resolved"])
  const search = () => document.querySelector("[aria-label='Search for an alert']")
  assert.deepEqual(results(), ["Rule ram2", "Rule cpu", "Rule échec", "All: machines2", "All: jobs"], "firing first")
  await type(search(), "ecHec")
  assert.deepEqual(results(), ["Rule échec"])
  await act(async () => search().dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true })))
  assert.ok(!search() && document.querySelector("[data-node]").textContent.includes("OK"))
  assert.deepEqual(titles(), ["Trigger: Alert, Rule échec"])
  await click(button("Change"))
  await pick("All: machines")
  assert.ok(document.querySelector("[data-node]").textContent.includes("2 firing"))
  await addNode("Flow", "Collect")
  await choose(document.querySelector("[aria-label='Wait for']"), "360")
  assert.equal(document.querySelector("[aria-label=Format]").value, "text")
  await addRole("Actionable", "Silence")
  assert.deepEqual(titles().at(-1), "Actionable: Silence")
  await type(document.querySelector("[aria-label=Hours]"), "48")
  const until = document.querySelector("[aria-label=Until]")
  assert.deepEqual([until.type, until.placeholder], ["text", "Date and time"])
  await act(async () => until.focus())
  assert.equal(until.type, "datetime-local")
  await type(until, "2026-12-28T09:00")
  await click(button("Run"))
  assert.deepEqual(saves()[0].graph.nodes.map(n => [n.type, n.value, n.params]),
    [["alert", "folder:machines", {}], ["collect", "360", {}], ["action", "grafana.silence", { hours: "48", until: "2026-12-28T09:00" }]])
  assert.equal(calls.findLast(([method]) => method === "POST")[2].output, "firing")
})

test("event: one, a category or a whole calendar, some time before", async () => {
  const at = new Date(Date.now() + 3 * 86_400_000).toISOString()
  server.events.events = [{ value: "team/u/1", title: "Report", calendar: "team", categories: ["Sales"], at }, { value: "team/2", title: "Old one", calendar: "team", categories: [], at: "2020-01-01T09:00:00Z" }]
  await mount()
  await click(button("Other"))
  await addRole("Trigger", "Calendar event")
  assert.deepEqual(all(".react-flow__handle.source").map(h => h.dataset.handleid), ["start", "end"])
  assert.deepEqual(all("[role=option] > :first-child").map(o => o.textContent), ["Report", "Old one", "All: Sales", "All: Our team"])
  await click(all("[role=option]")[0])
  assert.deepEqual(titles(), ["Trigger: Event, Report"])
  assert.match(document.querySelector("[data-node]").textContent, /Next: /)
  await choose(document.querySelector("[aria-label=When]"), "60")
  await addNode("Flow", "If")
  assert.ok(all("[aria-label=Field] option").some(o => o.value === "category"))
  await click(button("Run"))
  const [node] = saves()[0].graph.nodes
  assert.deepEqual([node.type, node.value, node.params], ["event", "team/u/1", { before: "60" }])
  assert.equal(calls.findLast(([method]) => method === "POST")[2].output, "start")
})

test("a node is turned off by its button, or with M", async () => {
  await mount()
  await click(button("News"))
  await click(document.querySelector("[data-node=a] [aria-label='Turn off']"))
  assert.ok(document.querySelector("[data-node=a]").classList.contains("is-off"))
  await click(document.querySelector("[data-node=c] [aria-label='Turn off']"))
  assert.ok(!button("Run"), "nothing to run from a start that is off")
  await click(button("Save"))
  assert.deepEqual(saves()[0].graph.nodes.map(n => n.off), [true, false, true])
  await click(document.querySelector("[data-node=a] .node-header"))
  await press("m")
  await click(button("Save"))
  assert.deepEqual(saves()[1].graph.nodes.map(n => n.off), [true, false, false])
})

test("logs: a source, a text, a period", async () => {
  await mount()
  await click(button("Other"))
  await addRole("Source", "Logs")
  await pick("web")
  assert.deepEqual(titles(), ["Source: Logs, web"])
  await type(document.querySelector("[aria-label='Text to find']"), 'says "no"')
  await choose(document.querySelector("[aria-label=Period]"), "360")
  await click(button("Test"))
  assert.equal(document.querySelector("[aria-label='Result']").textContent, "one line")
  await click(button("Save"))
  const [node] = saves()[0].graph.nodes
  assert.deepEqual([node.value, node.params], ['{container="web"} |= "says \\"no\\""', { minutes: "360" }])
  assert.equal(document.querySelector("[aria-label='Text to find']").value, 'says "no"')
})

test("logs: all the sources of an app, their errors, and a count for each", async () => {
  for (const plan of [{ source: "web", group: "" }, { source: "", group: "shop" }, { source: "", group: "a.b (c)" }]) for (const errors of [true, false]) for (const text of ["", 'a "b" \\'])
    assert.deepEqual(parseLogs(buildLogs({ label: "app", ...plan, errors, text })), { label: "app", ...plan, errors, text })
  for (const query of ['{a=~"x|y"}', '{a="b",c="d"}', '{a="b"} | json', 'rate({a="b"}[1m])']) assert.equal(parseLogs(query), null, query)
  await mount()
  await click(button("Other"))
  await addRole("Source", "Logs")
  const search = () => document.querySelector("[aria-label='Search the logs of…']"), field = label => document.querySelector(`[data-node] [aria-label='${label}']`)
  await type(search(), "api") // a single one: no group
  assert.deepEqual(results(), ["shop-api-1"])
  await type(search(), "shop")
  assert.equal(results().length, 3)
  await click(document.querySelector(".search-results li"))
  assert.equal(field("Source").textContent, "All with “shop” · 2")
  await choose(field("Level"), "errors")
  await choose(field("Output"), "source")
  assert.equal(field("Output").closest("[data-node]").querySelector(".socket-label").textContent, "Count")
  await click(button("Test"))
  assert.match(calls.at(-1)[1], /count=source/)
  await click(field("Source")) // another one: the rest stays
  await click(all(".search-results li").find(li => li.textContent === "web"))
  await click(button("Save"))
  const [node] = saves()[0].graph.nodes, plan = parseLogs(node.value)
  assert.deepEqual([plan.source, plan.errors, node.params], ["web", true, { count: "source" }])
})

test("metric: search among those that exist, filter, choose a period", async () => {
  for (const query of ["up", 'up{host="ma\\"rx"}', 'up{host="{{host}}"}', "sum without (instance) (increase(a_total[24h]))", 'sum without (instance) (increase(a_total{b="c"}[1h]))'])
    assert.equal(buildMetric(parseMetric(query)), query)
  for (const query of ["", "up == 0", "sum(up)", "a_total[1h]", 'up{a="b",c="d"}']) assert.equal(parseMetric(query), null, query)
  await mount()
  await click(button("Other"))
  await addRole("Trigger", "Alert")
  await pick("Rule ram")
  await addRole("Source", "Metric")
  const search = () => document.querySelector("[aria-label='Search for a metric']")
  await type(search(), "ended") // the description counts too
  assert.deepEqual(results(), ["Tasks finished"])
  await pick("Tasks finished")
  assert.deepEqual(titles(), ["Trigger: Alert, Rule ram", "Source: Metric, Tasks finished"])
  await choose(document.querySelector("[aria-label=Period]"), "24h")
  const value = async () => { await click(button("Save")); return saves().at(-1).graph.nodes[1].value }
  assert.equal(await value(), "sum without (instance) (increase(tasks_finished_total[24h]))")
  await click(all("button").filter(b => b.textContent === "Change").at(-1))
  await pick("Node load1")
  assert.ok(!document.querySelector("[aria-label=Period]"))
  await choose(document.querySelector("[aria-label=Filter]"), '["host","{{host}}"]')
  assert.equal(await value(), 'node_load1{host="{{host}}"}')
})

test("kafka: a topic, the fields of its last message, then a filter", async () => {
  assert.deepEqual(pathsOf({ a: { b: 1, "c.d": 2 }, e: [{ f: null }], g: ["x", "y"] }), [["a.b", "1"], ["e.f", ""], ["g", "x, y"]])
  assert.deepEqual([pathsOf("text"), pathsOf(undefined), pathsOf([])], [[], [], []])
  assert.deepEqual([nameFor("order.id", []), nameFor("id", []), nameFor("a.b", ["b", "a_b"]), nameFor("text", [])], ["order_id", "message_id", "a_b_2", "message_text"])
  await mount()
  await click(button("Other"))
  await addRole("Trigger", "Message of a topic")
  await type(document.querySelector("[aria-label='Search for a topic']"), "orders")
  await pick("orders.events")
  assert.deepEqual(titles(), ["Trigger: Kafka, orders.events"])
  await click(button("Add a field"))
  assert.deepEqual(results(), ["order.id42", "order.lines.namepen", "id7"])
  await pick("order.id")
  await click(button("Add a field"))
  await pick("pen")
  const names = () => all("[aria-label=Name]")
  await type(names()[0], "")
  await type(names()[0], "name")
  assert.equal(names()[0].value, "name", "taken: only a draft")
  await type(names()[0], "num ber")
  await click(button("Last message"))
  assert.match(document.querySelector("[aria-label='Last message']").textContent, /"id": 42/)
  await addNode("Flow", "If")
  assert.deepEqual(all("[aria-label=Field] option").map(o => o.value), ["", "num_ber", "name"])
  await click(button("Run"))
  const [node] = saves()[0].graph.nodes
  assert.deepEqual([node.type, node.value, node.params], ["kafka", "orders.events", { num_ber: "order.id", name: "order.lines.name" }])
  await click(button("Remove name"))
  await click(button("Add a field"))
  await click(button("Path"))
  await type(all("[aria-label=Path]")[1], "id")
  await click(button("Save"))
  assert.deepEqual(saves()[1].graph.nodes[0].params, { num_ber: "order.id", field: "id" })
})

test("a query: its :names are sockets, typed or brought by a cable", async () => {
  assert.deepEqual(placeholders("SELECT ':a', x::int, 'it''s :b', \"c:d\" -- :e\n /* :f */ WHERE t > '12:30' AND a[1:2] = :g AND b = :g OR c=:h_1::int"), ["g", "h_1"])
  await mount()
  await click(button("News"))
  await addRole("Source", "CRM")
  const node = () => all(".planner-node").at(-1), sockets = () => [...node().querySelectorAll(".socket-label")].map(e => e.textContent)
  assert.match(node().querySelector(".node-header").textContent, /CRM.*Read/)
  await type(node().querySelector("textarea"), "SELECT * FROM people WHERE id = :id AND city = :city")
  assert.deepEqual(sockets(), ["Rows", "Trigger", "id", "city"])
  await type(node().querySelector("[aria-label=id]"), "4")
  await click([...node().querySelectorAll("button")].find(b => b.textContent === "Test"))
  assert.deepEqual(calls.find(([, path]) => path === "databases/crm/try")[2], { sql: "SELECT * FROM people WHERE id = :id AND city = :city", values: { id: "4" } })
  await click(node().querySelector("[aria-label=Choose]"))
  await pick("Shop")
  assert.deepEqual(sockets(), ["Rows", "Trigger", "id", "city"], "the query stays, for another database")
  await type(node().querySelector("textarea"), "SELECT 1")
  await addRole("Actionable", "Shop")
  await click(button("Save"))
  const [{ graph }] = saves()
  assert.deepEqual(graph.nodes.slice(-2).map(n => [n.type, n.value, n.params]), [["dbread", "shop", { sql: "SELECT 1" }], ["dbwrite", "shop", {}]])
  const nodes = [{ id: "a", type: "integer", data: {} }, { id: "w", type: "dbwrite", data: { value: "shop", params: { sql: "DELETE FROM a WHERE id = :id" } } }]
  const cable = targetHandle => ({ source: "a", target: "w", sourceHandle: null, targetHandle })
  assert.ok(canConnect(cable("set.id"), nodes, []) && !canConnect(cable("set.other"), nodes, []))
})

test("new rows: a database, a table, how often", async () => {
  await mount()
  await click(button("News"))
  await addRole("Trigger", "New rows")
  const choose = async (label, value) => { await act(async () => { const field = all(`.planner-node:last-of-type select[aria-label="${label}"], select[aria-label="${label}"]`).at(-1); field.value = value; field.dispatchEvent(new window.Event("change", { bubbles: true })) }); await settle() }
  await choose("Table", "visits")
  await choose("Date", "left")
  await choose("Interval", "60")
  await click(button("Save"))
  assert.deepEqual(saves()[0].graph.nodes.at(-1).params, { table: "visits", column: "left", minutes: "60" })
  await choose("Table", "orders")
  assert.equal(all('select[aria-label="Date"]').length, 0, "a number says it all")
})

test("Grafana down: the editor still works and keeps the choices", async () => {
  server.grafana = json(502, { detail: { message: "Grafana does not answer." } })
  server.workflows[1].graph = { nodes: [{ id: "g", type: "alert", value: "ram" }, { id: "l", type: "logs", value: '{a="b"} | json' }], edges: [] }
  await mount()
  await click(button("Other"))
  assert.ok(document.querySelector("[data-node=g]").textContent.includes("Grafana does not answer."))
  assert.deepEqual(titles(), ["Trigger: Alert, ram", "Source: Logs"])
  assert.equal(document.querySelector("[aria-label='LogQL query']").value, '{a="b"} | json')
  assert.ok(button("Save").disabled)
})

test("with a finger: a node is set in a sheet, and only moves when selected", async () => {
  touch.set(true)
  await mount()
  await click(button("News"))
  assert.ok(!document.querySelector("textarea") && !button("Delete this node"))
  assert.equal(all(".react-flow__node.draggable").length, 0)
  await click(document.querySelector("[data-node=p] .node-header"))
  assert.deepEqual(all(".react-flow__node.draggable").map(n => n.dataset.id), ["p"])
  assert.deepEqual(all(".sheet > header button").map(b => b.getAttribute("aria-label")), ["Turn off", "Duplicate", "Delete", "Close"])
  await type(document.querySelector(".sheet textarea"), "Good evening")
  await click(button("Close"))
  assert.ok(!document.querySelector(".sheet"))
  await click(button("Save"))
  assert.equal(saves()[0].graph.nodes[1].value, "Good evening")
  touch.set(false)
})

const ACCESS = { password: true, token: false, address: "https://t.example", addressSet: true, accounts: { issuer: "", client: "", users: "", hasSecret: false, back: "https://t.example/api/login/callback" },
  tokens: [{ id: 3, name: "Grafana", hint: "4f2a", used_at: null }], sharedToken: false, canKeep: true,
  secrets: [{ slug: "office", name: "Office", url: "https://a.example/run", header: "Authorization", lost: false, used: [] }] }

test("settings, access: the password, a token shown once, and a secret that stays hidden", async () => {
  server.settings = { editable: true, access: ACCESS, agents: [], actions: [], signals: [], calendars: [], databases: [], languages: ["en"], services: {}, general: { TISSERIN_WORKERS: "4" }, deployment: {} }
  const last = method => calls.findLast(([m]) => m === method), field = name => document.querySelector(`[aria-label="${name}"]`)
  await mount()
  await click(button("Settings"))
  await click(all(".config-nav button").find(b => b.textContent === "Access"))
  await click(button("Edit Password"))
  await type(field("New password"), "long enough")
  await type(field("Again"), "long enougH")
  await click(button("Save"))
  assert.ok(document.querySelector("[role=alert]").textContent.includes("different") && !last("PUT"))
  await type(field("Again"), "long enough")
  await click(button("Save"))
  assert.deepEqual(last("PUT").slice(1), ["access/password", { password: "long enough" }])
  await click(button("New token"))
  await type(field("Name"), "GitHub")
  await click(button("Save"))
  assert.deepEqual(last("POST").slice(1), ["access/tokens", { name: "GitHub" }])
  assert.equal(field("Token").value, "tis_once")
  await click(button("Done"))
  assert.ok(!field("Token"))
  await click(button("Edit Office"))
  assert.ok(field("Value").disabled)
  await type(field("Name"), "The office")
  await click(button("Save"))
  assert.deepEqual(last("PUT").slice(1), ["access/secrets/office", { name: "The office", url: "https://a.example/run", header: "Authorization", value: null, new: false }])
  await click(button("Add a secret"))
  await type(field("Name"), "Été, LLM")
  await type(field("Sent only to"), "https://llm.example/v1")
  await type(field("Value"), "Bearer x")
  await click(button("Test"))
  assert.deepEqual(last("POST").slice(1), ["access/secrets/test", { address: "https://llm.example/v1" }])
  await click(button("Save"))
  assert.equal(last("PUT")[1], "access/secrets/ete-llm")
})

test("settings: an agent is changed, its secret stays hidden, and the editor follows", async () => {
  const service = (values, secret = "") => ({ values, secret, hasSecret: !!secret })
  const before = settings.agents
  server.offer = { agents: [{ slug: "guard", name: "Guard" }] }
  server.changes = [{ id: 4, kind: "setting", about: "Agents", name: "guard", author: "ana", created_at: "2026-12-25T08:00:00Z", removed: false, current: true },
    { id: 3, kind: "setting", about: "Agents", name: "guard", author: "", created_at: "2026-12-24T08:00:00Z", removed: false, current: false }]
  server.settings = { editable: true, actions: [], signals: [], calendars: [], databases: [], languages: ["en", "fr"],
    agents: [{ slug: "guard", name: "Guard", used: ["News"], by: "http", url: "https://a.example/run", headers: ["Authorization"] }, { slug: "local", name: "Local", used: [], by: "command", command: "claude" }],
    services: { grafana: service({ GRAFANA_URL: "https://g.example", GRAFANA_FOLDER: "", GRAFANA_GROUP_BY: "" }, "GRAFANA_TOKEN"), loki: service({ LOKI_URL: "" }), prometheus: service({ PROMETHEUS_URL: "" }), kafka: service({ KAFKA_BOOTSTRAP: "" }), email: service({ SMTP_HOST: "" }) },
    general: { TISSERIN_WORKERS: "4" }, deployment: { version: "1", address: "http://x", accounts: "", users: [], token: true, webhookToken: true, plugins: [], answers: [] } }
  server.settings.access = ACCESS
  const last = method => calls.findLast(([m]) => m === method)
  await mount()
  await click(button("Settings"))
  await choose(document.querySelector("[aria-label=Theme]"), "dark") // General comes first
  assert.equal(document.documentElement.dataset.theme, "plan-dark")
  await choose(document.querySelector("[aria-label=Theme]"), "")
  assert.ok(!document.documentElement.dataset.theme)
  await click(all(".config-nav button").find(b => b.textContent.startsWith("Agents")))
  assert.ok(!button("Edit Local")) // a command is set at deployment
  await click(button("Edit Guard"))
  assert.ok(button("Remove").disabled && document.querySelector("[aria-label=Value]").disabled)
  await type(document.querySelector("[aria-label=Address]"), "https://a.example/other")
  await click(button("Save"))
  assert.deepEqual(last("PUT").slice(1), ["settings/agents/guard", { name: "Guard", by: "http", url: "https://a.example/other", topic: "", fields: "", new: false, headers: [{ name: "Authorization", value: null }] }])
  assert.equal(settings.agents[0].name, "Guard")
  assert.ok(!button("Add an agent")) // deprecated: only those already declared
  await click(all(".config-nav button").find(b => b.textContent.startsWith("Signals")))
  await click(button("Add a signal"))
  await type(document.querySelector("[aria-label=Name]"), "Night Reader")
  assert.equal(document.querySelector("[aria-label=Identifier]").value, "night.reader")
  await click(all(".config-nav button").find(b => b.textContent.startsWith("Connections")))
  await click(button("Edit Grafana"))
  await click(button("Replace"))
  await type(document.querySelector("[aria-label=Token]"), "new")
  await click(button("Save"))
  assert.deepEqual(last("PUT").slice(1), ["settings", { GRAFANA_TOKEN: "new" }]) // only what changed
  await click(button("History"))
  await click(button("Restore"))
  assert.equal(last("POST")[1], "changes/3/restore")
  settings.agents = before
})

test("a new workflow is only saved once it holds something", async () => {
  await mount()
  await click(button("New workflow"))
  await type(document.querySelector("[aria-label='Name of the workflow']"), "Draft")
  assert.ok(button("Save").disabled)
  await press("s", { ctrlKey: true })
  await click(button("Back"))
  assert.ok(!button("Draft"))
  assert.ok(!calls.some(([method]) => method !== "GET"))
  await click(button("New workflow"))
  await addNode("Write", "Prompt")
  await click(button("Save"))
  assert.deepEqual(calls.filter(([method]) => method !== "GET").map(c => c.slice(0, 2)), [["POST", "workflows"]])
  assert.deepEqual(JSON.parse(localStorage.getItem("tisserin")), { active: 9 })
  assert.ok(button("Save").disabled && document.querySelector("[data-node]"))
})

test("a workflow that has a name saves itself", async () => {
  const pause = () => act(() => new Promise(resolve => setTimeout(resolve, 1150)))
  const sent = () => calls.filter(([method]) => method !== "GET").map(c => c.slice(0, 2).join(" "))
  const field = () => document.querySelector("[aria-label='Name of the workflow']")
  await mount()
  await click(button("New workflow"))
  await addNode("Write", "Prompt")
  await pause()
  assert.deepEqual(sent(), [], "it has no name of its own yet")
  await type(field(), "QA Daily ")
  const node = document.querySelector("[data-node]")
  await pause()
  assert.deepEqual([sent(), server.workflows.at(-1).name, field().value], [["POST workflows"], "QA Daily", "QA Daily "])
  assert.equal(document.querySelector("[data-node]"), node, "the graph is not drawn anew: a text being typed keeps the cursor")
  assert.ok(!document.querySelector("[title='Unsaved changes']"))
  await type(document.querySelector("[data-node] textarea"), "Check")
  await pause()
  assert.deepEqual([sent().slice(1), server.workflows.at(-1).graph.nodes[0].value], [["PUT workflows/9"], "Check"])
  await pause()
  assert.equal(sent().length, 2, "nothing changed")
  // Refused, as one that is on and not complete: it says nothing, keeps its dot, and does not insist.
  server.refuse = { PUT: json(422, { detail: { message: "This workflow cannot run yet.", errors: [] } }) }
  await type(document.querySelector("[data-node] textarea"), "")
  await pause()
  await pause()
  assert.equal(sent().length, 3)
  assert.ok(!document.querySelector("[role=alert]") && document.querySelector("[title='Unsaved changes']"))
  server.refuse = null
  await type(document.querySelector("[data-node] textarea"), "Check again")
  await pause()
  assert.equal(server.workflows.at(-1).graph.nodes[0].value, "Check again")
})

test("what is not saved comes back when the page is opened again", async () => {
  const again = async () => { await act(async () => root.unmount()); await mount() }
  const pause = () => act(() => new Promise(resolve => setTimeout(resolve, 450)))
  const kept = () => Object.keys(localStorage).filter(key => key.startsWith("tisserin-draft:"))
  await mount()
  await click(button("New workflow"))
  await addNode("Write", "Prompt")
  await type(document.querySelector("[aria-label='Name of the workflow']"), "Daily")
  await pause()
  await again()
  assert.equal(document.querySelector("[aria-label='Name of the workflow']").value, "Daily")
  assert.equal(all("[data-node]").length, 1)
  await click(button("Save"))
  await pause()
  assert.deepEqual([kept(), server.workflows.at(-1).name], [[], "Daily"])
  // One that is already saved, then changed elsewhere: the draft does not replace it silently.
  await type(document.querySelector("[aria-label='Name of the workflow']"), "Weekly")
  await pause()
  server.workflows.at(-1).version = 4
  await again()
  assert.equal(document.querySelector("[aria-label='Name of the workflow']").value, "Weekly")
  await click(button("Save"))
  assert.equal(saves().at(-1).version, 1)
  // Discarded on purpose, as it cannot be saved: it does not come back.
  server.refuse = { PUT: json(422, { detail: { message: "This workflow cannot run yet.", errors: [] } }) }
  await type(document.querySelector("[aria-label='Name of the workflow']"), "Gone")
  await act(() => new Promise(resolve => setTimeout(resolve, 1150)))
  globalThis.confirm = () => true
  await click(button("Back"))
  await click(button("Discard Gone"))
  await pause()
  assert.deepEqual(kept(), [])
})

test("home: health, what failed, on and off", async () => {
  const id = "11111111-1111-1111-1111-111111111111"
  server.home = { failed: [{ id, workflow_id: 1, name: "News", created_at: "2026-12-24T10:00:00Z", error: "Reviewer: no answer", nodes: ["a"] }],
    last: [{ id, workflow_id: 1, name: "News", status: "failed", created_at: "2026-12-24T10:00:00Z" }], coming: [{ workflow_id: 2, name: "Other", next_at: new Date(Date.now() + 86_400_000).toISOString() }] }
  await mount()
  assert.match(document.querySelector(".home-health").textContent, /EngineRunningWorkersDatabase3 ms/)
  const places = document.querySelector(".home-places")
  assert.equal(places.getAttribute("aria-label"), "3 of 8 busy")
  assert.deepEqual([...places.querySelectorAll("span")].map(w => [...w.children].map(i => +i.classList.contains("is-busy")).join("")), ["1110", "0000"])
  assert.match(document.querySelector(".home-line:not(.home-head)").textContent, /NewsEvery day at 09:00/)
  assert.match(document.querySelector(".home-side").textContent, /Tomorrow/)
  await click(button("Retry"))
  assert.deepEqual(calls.findLast(([m]) => m === "POST"), ["POST", `runs/${id}/retry`, { node: "a" }])
  await click(document.querySelector("[aria-label='News: on']"))
  const [, path, body] = calls.findLast(([m]) => m === "PUT")
  assert.deepEqual([path, body.enabled, body.version], ["workflows/1", true, 3])
  server.home = { health: { database: null, engines: 0, workers: 0, places: 0, busy: 0, waiting: 0, inbox: 0 }, workflows: undefined }
  await click(button("Settings"))
  await click(button("Workflows"))
  assert.match(document.querySelector(".home").textContent, /DatabaseDoes not answer/)
  assert.ok(!document.querySelector(".home-line"))
})

test("a workflow that fails: which one is watched, from the address in a message", async () => {
  server.workflows[1].graph = { nodes: [{ id: "f", type: "failure", value: "any", params: {} }], edges: [] }
  sessionStorage.setItem("open", "2")
  await mount()
  assert.equal(sessionStorage.getItem("open"), null)
  const node = document.querySelector("[data-node]")
  assert.match(node.textContent, /Failed.*Works again/s)
  await click(node)
  const choice = document.querySelector("select[aria-label=Workflow]")
  assert.deepEqual([...choice.options].map(o => o.textContent), ["Any workflow", "News · #1"], "never itself")
  assert.ok(!/Finished|Succeeded/.test(node.textContent), "not for every run of every workflow")
  await act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, "value").set.call(choice, "1")
    choice.dispatchEvent(new window.Event("change", { bubbles: true }))
  })
  await click(button("Save"))
  assert.equal(calls.findLast(([m]) => m === "PUT")[2].graph.nodes[0].value, "1")
  assert.match(node.textContent, /Finished.*Succeeded.*Failed.*Works again/s)
})

test("a group: made from nodes, linked, edited for all, and unlinked", async () => {
  server.workflows[0].graph = { nodes: [...GRAPH.nodes, { id: "b", type: "action", value: "plugin.tickets", params: { team: "ops" } }, { id: "z", type: "agent", value: "a1" }],
    edges: [...GRAPH.edges, { source: "p", target: "a" }, { source: "a", target: "b" }, { source: "b", target: "z" }] }
  await mount()
  await click(button("News"))
  assert.ok(!button("Group"))
  await press("Shift")
  const { groupable, grouped, unfold, detach } = await import("./groups.js")
  const flow = toFlow(server.workflows[0]), choose = (...ids) => flow.nodes.map(n => ({ ...n, selected: ids.includes(n.id) }))
  assert.equal(groupable(choose("p", "b"), flow.edges), null, "what is between them would loop")
  const chosen = groupable(choose("c", "a", "b"), flow.edges)
  assert.deepEqual(chosen.map(n => n.id), ["a", "b"], "a trigger stays outside")
  const { content, link } = grouped(flow.nodes, flow.edges, chosen)
  assert.deepEqual(content.graph.nodes.map(n => [n.type, n.value]), [["agent", "a1"], ["action", "plugin.tickets"], ["input", "Input"], ["output", "Text"]])
  settings.groups = [{ id: 5, version: 1, name: "Sum up", workflows: [], ...content }]
  server.groups = settings.groups
  const linked = link(5)
  assert.deepEqual(linked.nodes.map(n => n.type), ["cron", "prompt", "agent", "linked"])
  assert.equal(linked.edges.length, 3)
  const steps = unfold(linked.nodes, linked.edges)
  assert.deepEqual([steps.nodes.length, steps.edges.length], [5, 4])
  assert.ok(steps.edges.every(e => !e.target.includes("undefined")) && steps.edges.filter(e => e.via.length).length === 3)
  const back = detach(linked.nodes, linked.edges, () => true)
  assert.deepEqual([back.nodes.map(n => n.type).sort(), back.edges.length], [flow.nodes.map(n => n.type).sort(), 4])

  // In the editor: added linked, then copied; its own tab; a note.
  await act(async () => root.unmount())
  await mount()
  await addNode("Groups", "Sum up")
  assert.match(all("[data-node]").at(-1).textContent, /Sum up/)
  assert.equal(all("[data-node]").at(-1).querySelectorAll(".node-held svg").length, 2)
  await click(button("Unlink: keep a copy"))
  assert.equal(all("[data-node]").length, 7)
  await addNode("Write", "Note")
  await type(document.querySelector(".note textarea"), "Hello\nyou")
  await click(button("Save"))
  const note = saves().at(-1).graph.nodes.at(-1), { width, height } = saves().at(-1).layout[note.id]
  assert.deepEqual([note.type, note.value, width, height], ["note", "Hello\nyou", 320, 96])
  await click(button("Workflows"))
  server.home = { groups: server.groups }
  await click(button("Settings"))
  await click(button("Workflows"))
  await click(document.querySelector(".home-line.is-group button"))
  assert.ok(!document.querySelector("[aria-label=On]") && !button("Export") && !button("Run"))
  await type(document.querySelector("[aria-label='Name of the group']"), "Sums")
  await click(button("Save"))
  const [, path, body] = calls.findLast(([m]) => m === "PUT")
  assert.deepEqual([path, body.name, body.version], ["groups/5", "Sums", 1])
  assert.ok(button("Save").disabled)
  settings.groups = []
})

test("a workflow made to be called, and the one that calls it", async () => {
  server.calls = [{ id: 7, name: "Fix it", ready: true, workflows: ["News"], start: "Problem", inputs: [{ id: "r", name: "Place" }], outputs: [{ id: "o", name: "Report" }], nodes: [{ type: "agent", value: "a1" }] }]
  server.workflows.push({ id: 7, name: "Fix it", version: 1, enabled: true, triggers: [], graph: { nodes: [{ id: "i", type: "in", value: "Problem" }, { id: "r", type: "in", value: "Place" }, { id: "a", type: "agent", value: "a1" }, { id: "o", type: "out", value: "Report" }], edges: [{ source: "i", target: "a" }, { source: "a", target: "o" }] } })
  await mount()
  await click(button("News"))
  await addNode("Workflows", "Fix it")
  const node = all("[data-node]").at(-1)
  assert.match(node.textContent, /Fix it.*Report.*Failed.*Problem.*Place/s)
  assert.equal(node.querySelectorAll(".node-held svg").length, 1)
  await click(button("Save"))
  assert.deepEqual([saves().at(-1).graph.nodes.at(-1).type, saves().at(-1).graph.nodes.at(-1).value], ["call", "7"])
  const call = { id: "x", type: "call", data: { value: "7" } }, a = { id: "a", type: "agent", data: { value: "a1" } }
  assert.ok(canConnect({ source: "x", target: "a", sourceHandle: "out.o" }, [call, a], []) && canConnect({ source: "a", target: "x", targetHandle: "set.r" }, [call, a], []))
  assert.ok(!canConnect({ source: "x", target: "a", sourceHandle: "out.gone" }, [call, a], []))

  await click(button("Open the workflow"))
  assert.equal(document.querySelector("[aria-label='Name of the workflow']").value, "Fix it")
  assert.ok(!document.querySelector("[aria-label=On]") && button("Delete").disabled, "no switch, and it is used")
  assert.equal(document.querySelector("[aria-label='Workflows that use it: 1']").title, "News")
  assert.deepEqual(all("[data-node] [aria-label=Name]").map(i => i.value), ["Problem", "Place", "Report"])
  await rightClick()
  assert.ok(!document.querySelector('.add-menu [aria-label="Workflows"]'), "not itself")
  settings.calls = []
})

test("nodes that cannot work here are not offered", async () => {
  const { catalog, kindsOf } = await import("./graph.js")
  const { databases } = settings
  Object.assign(settings, { alerts: false, logs: false, metrics: false, kafka: false, databases: [] })
  const tools = { agents: [], signals: [], actions: [] }
  assert.deepEqual(catalog(tools)[0][1].map(i => i.type), ["trigger", "actionable"])
  assert.deepEqual(kindsOf("actionable", tools).map(k => k.type), ["http"])
  assert.deepEqual(kindsOf("trigger", tools).map(k => k.type), ["cron", "date", ...settings.calendars.length ? ["event"] : [], "button", "failure"])
  const signals = ["grafana.alert", "grafana.webhook"].map(name => ({ name, app: "grafana", topic: "", fields: [] })) // the first is that of the Alert trigger
  assert.deepEqual(kindsOf("trigger", { ...tools, signals }).filter(k => k.type === "signal").map(k => k.title), ["grafana.webhook"])
  Object.assign(settings, { alerts: true, logs: true, metrics: true, kafka: true, databases })
})
