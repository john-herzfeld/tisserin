import { Background, BackgroundVariant, Controls, Panel, ReactFlow, SelectionMode } from "@xyflow/react"
import "@xyflow/react/dist/style.css"
import "./editor.css"
import { createPortal } from "react-dom"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { api, when } from "./api.js"
import { cableUnder, edgeTypes } from "./cable.jsx"
import { arrange, become, cableKind, CABLES, cableTo, canConnect, catalog, fromFlow, inputsOf, link, reach, ready as readyMade, signature, through, toFlow, TYPES, variables } from "./graph.js"
import { canRedo, canUndo, redo, remember, undo } from "./history.js"
import { Icon } from "./icons.jsx"
import { AddMenu } from "./menu.jsx"
import { Editor, NodeSheet, nodeTypes } from "./nodes.jsx"
import { LineProgress, progressOf, STEPS } from "./progress.jsx"
import { exported, parseExport } from "./transfer.js"
import { settings, t } from "./settings.js"
import { Configure } from "./configure.jsx"
import { Sheet, useTouch } from "./touch.jsx"

const RUNS = { running: [t("Running"), "badge-info"], done: [t("Done"), "badge-success"],
  failed: [t("Failed"), "badge-error"], cancelled: [t("Cancelled"), "badge-warning"] }
// Done at once, by Tisserin itself: only their failures are worth a line.
const INSIDE = ["union", "filter", "group", "foreach", "collect", "if", "math", "bool", "keyvalue", "tojson", "preview", "split", "strip", "replace", "contains", "length", "count"]
const OUTSIDE = ["agent", "action", "logs", "metric"] // may work the next time
const STORE = "tisserin", SETTINGS = "settings"
const isTyping = target => target instanceof Element && target.closest("input, textarea, select")
// Not randomUUID, which browsers only offer over https or on localhost.
const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(4)), byte => byte.toString(16).padStart(2, "0")).join("")

const Badge = ({ of: [label, color] }) => <span className={`badge badge-sm ${color}`}>{label}</span>

function openTab(workflow) {
  return { id: workflow.id, name: workflow.name, ...toFlow(workflow), errors: [], notice: null, ...savedState(workflow) }
}
// What the server knows of the workflow, apart from what is on the screen.
function savedState(workflow) {
  return { version: workflow.version, enabled: workflow.enabled, triggers: workflow.triggers,
    saved: signature(workflow.name, toFlow(workflow)) }
}
// A new workflow only exists on the screen until it is saved, and an empty one is not saved.
const newTab = () => openTab({ id: `new-${newId()}`, name: t("New workflow"), version: 0, enabled: false, triggers: [], graph: { nodes: [], edges: [] }, layout: {} })
const isNew = tab => typeof tab.id !== "number"
const isDirty = tab => signature(tab.name, tab) !== tab.saved && !(isNew(tab) && !tab.nodes.length)
const canSave = tab => tab.nodes.length > 0 && !!tab.name.trim()

/** A tab once a shared schema was saved: the server changed the workflow in the same way. */
function follow(tab, name, content, effect) {
  const nodes = tab.nodes.map(n => {
    const data = { ...n.data, ...n.data.params.schema === name && { value: content }, ...effect?.nodes[n.id] }
    return { ...n, data }
  })
  const next = { ...tab, nodes, version: effect?.version ?? tab.version }
  return isDirty(tab) ? next : { ...next, saved: signature(next.name, next) }
}

/** The cables, without those of a socket this change removes. */
function connected(edges, id, nodes, change) {
  const node = nodes.find(n => n.id === id)
  if (!node || change.value === undefined) return edges
  const inputs = inputsOf({ ...node, data: { ...node.data, ...change } })
  return edges.filter(e => e.target !== id || (e.targetHandle ?? "") in inputs)
}

function remembered() {
  try {
    const { open, active } = JSON.parse(localStorage.getItem(STORE))
    return { open: open.filter(Number.isInteger), active }
  } catch {
    return { open: [], active: null }
  }
}

function List({ workflows, open, create, load }) {
  return (
    <div className="card bg-base-100 shadow-sm"><div className="card-body">
      <div className="flex items-center justify-between">
        <h1 className="card-title">Workflows</h1>
        <span className="flex gap-2">
          <label className="btn btn-sm">{t("Import")}
            <input type="file" accept=".json,application/json" className="sr-only" aria-label={t("Import")} onChange={event => {
              const [file] = event.target.files
              event.target.value = "" // the same file can be chosen again
              if (file) load(file)
            }} /></label>
          <button className="btn btn-primary btn-sm" onClick={create}>{t("New workflow")}</button>
        </span>
      </div>
      {settings.pluginProblems.map(({ file, text }) => <div key={file} role="alert" className="alert alert-warning">{t("Plug-in {file}: {text}", { file, text })}</div>)}
      {!workflows ? <p>{t("Loading…")}</p> : !workflows.length ? <p>{t("No workflow")}</p> :
        <div className="overflow-x-auto"><table className="table">
          <thead><tr><th>{t("Name")}</th><th>{t("Status")}</th><th className="max-sm:hidden">{t("Next")}</th><th>{t("Last")}</th></tr></thead>
          <tbody>{workflows.map(w => <tr key={w.id}>
            <td><button className="link font-medium" onClick={() => open(w.id)}>{w.name}</button></td>
            <td><Badge of={w.enabled ? [t("On"), "badge-success"] : [t("Off"), "badge-ghost"]} /></td>
            <td className="max-sm:hidden">{when(w.next_at)}</td>
            <td>{w.last_status ? <Badge of={RUNS[w.last_status]} /> : "—"}</td>
          </tr>)}</tbody>
        </table></div>}
    </div></div>
  )
}

/** What a step answered. */
function Step({ run, step, name, close }) {
  const [found, setFound] = useState(null)
  useEffect(() => {
    let current = true
    api(`runs/${run}/steps/${encodeURIComponent(step.key)}`).catch(error => ({ error: error.message })).then(answer => current && setFound(answer))
    return () => { current = false }
  }, [run, step.key, step.status])
  return createPortal(
    <div className="modal modal-open" role="dialog" aria-label={name} onKeyDown={event => event.key === "Escape" && close()}>
      <div className="modal-box max-w-4xl flex flex-col gap-3">
        <h2 className="font-semibold">{name} <Badge of={STEPS[step.status]} /></h2>
        {!found ? <p>{t("Loading…")}</p> : <>
          {found.error && <p className="text-error whitespace-pre-wrap break-words">{found.error}</p>}
          {found.output && <pre className="step-text" aria-label={t("Answer")}>{found.output}</pre>}
          {found.input && <details><summary className="cursor-pointer">{t("Input")}</summary><pre className="step-text">{found.input}</pre></details>}
        </>}
        <div className="flex justify-end gap-2">
          {step.url && <a className="btn btn-sm" href={step.url} target="_blank" rel="noreferrer">{t("Open")}</a>}
          <button autoFocus className="btn btn-primary btn-sm" onClick={close}>{t("Close")}</button>
        </div>
      </div>
      <div className="modal-backdrop" onClick={close} />
    </div>, document.body)
}

function Runs({ runs, cancel, retry }) {
  const [shown, setShown] = useState(null) // { run, key }
  const [opened, setOpened] = useState(null) // the node whose steps are listed one by one
  const step = shown && runs.find(r => r.id === shown.run)?.steps.find(s => s.key === shown.key)
  const name = ({ type, value }) => type === "agent" ? settings.agents.find(a => a.slug === value)?.name ?? value
    : type === "action" ? settings.actions.find(a => a.name === value)?.label ?? value : type === "tojson" || TYPES[type].family === "text" ? TYPES[type].label : `${TYPES[type].label} ${value}`
  const again = (run, node, { type, off }, failed) => failed > 0 && !off && OUTSIDE.includes(type) && ["failed", "running"].includes(run.status)
    && <button className="btn btn-xs" title={t("Only what failed, with the same input")} onClick={() => retry(run.id, node)}>{t("Retry")}</button>
  const one = (run, step, label) => <span key={step.key} title={step.error}><button className="link" onClick={() => setShown({ run: run.id, key: step.key })}>{label}</button>
    {" "}<Badge of={step.off ? [t("Off"), "badge-ghost"] : STEPS[step.status]} /></span>
  return (
    <div className="card bg-base-100 shadow-sm"><div className="card-body">
      <h2 className="card-title">{t("Runs")}</h2>
      {!runs.length ? <p>{t("None")}</p> :
        <div className="overflow-x-auto"><table className="table table-sm">
          <thead><tr><th>{t("Started")}</th><th>{t("Status")}</th><th>{t("Steps")}</th><th></th></tr></thead>
          <tbody>{runs.map(run => <tr key={run.id}>
            <td className="whitespace-nowrap">{when(run.created_at)}</td>
            <td><Badge of={RUNS[run.status]} /></td>
            <td><div className="flex flex-wrap items-center gap-x-4 gap-y-1">{[...Map.groupBy(run.steps, s => s.node_id)].filter(([, steps]) => !INSIDE.includes(steps[0].type) || steps.some(s => s.status === "failed")).map(([node, steps]) => {
              const progress = progressOf(steps), group = `${run.id} ${node}`, isOpen = opened === group
              if (progress.total === 1) return <span key={node} className="inline-flex items-center gap-2">{one(run, steps[0], name(steps[0]))}{again(run, node, steps[0], progress.failed)}</span>
              return <span key={node} className={isOpen ? "w-full" : ""}>
                <span className="inline-flex items-center gap-2"><button className="link" aria-expanded={isOpen} onClick={() => setOpened(isOpen ? null : group)}>{name(steps[0])}</button><LineProgress of={progress} />{again(run, node, steps[0], progress.failed)}</span>
                {isOpen && <span className="flex flex-wrap gap-x-4 gap-y-1 py-1">{steps.map(s => one(run, s, s.key.split("~").slice(1).join("~") || name(s)))}</span>}</span>
            })}</div></td>
            <td>{run.status === "running" && <button className="btn btn-xs" onClick={() => cancel(run.id)}>{t("Cancel")}</button>}</td>
          </tr>)}</tbody>
        </table></div>}
      {step && <Step run={shown.run} step={step} name={name(step)} close={() => setShown(null)} />}
    </div></div>
  )
}

export function App() {
  const [tabs, setTabs] = useState([])
  const [active, setActive] = useState(null) // null: the list; SETTINGS: the settings
  const [offer, setOffer] = useState(0) // goes up when the settings change what the editor offers
  const [workflows, setWorkflows] = useState(null)
  const [runs, setRuns] = useState([])
  const [monitoring, setMonitoring] = useState({ rules: [], sources: [], events: [], error: "", logsError: "", eventsError: "" })
  const [schemas, setSchemas] = useState([]) // those that workflows share
  const [menu, setMenu] = useState(null) // { x, y, from }: where, and the socket of a cable dropped on nothing
  const [aimed, setAimed] = useState(null) // the cable a dragged node would go on
  const [failure, setFailure] = useState("")
  const [busy, setBusy] = useState(false)
  const [more, setMore] = useState(false) // with a finger: the sheet of the runs
  const touch = useTouch()
  const [ready, setReady] = useState(false)
  const views = useRef({}) // the view of each tab
  const flow = useRef(null)
  const canvas = useRef(null)
  const pointer = useRef(null) // last position of the mouse over the graph
  const tab = tabs.find(t => t.id === active)

  const patch = useCallback((id, change, joined) => setTabs(all => all.map(t =>
    t.id === id ? remember(t, { ...t, ...(typeof change === "function" ? change(t) : change) }, joined) : t)), [])
  const step = useCallback((id, move) => setTabs(all => all.map(t => t.id === id ? move(t) : t)), [])
  const attempt = useCallback(async action => {
    try {
      setFailure("")
      return await action()
    } catch (error) {
      setFailure(error.message)
    }
  }, [])

  const refreshList = useCallback(() => attempt(async () => setWorkflows(await api("workflows"))), [attempt])
  const open = useCallback(id => attempt(async () => {
    if (!tabs.some(t => t.id === id)) {
      const workflow = await api(`workflows/${id}`)
      setTabs(all => all.some(t => t.id === id) ? all : [...all, openTab(workflow)])
    }
    setActive(id)
  }), [attempt, tabs])

  // Opens the tabs of the last visit again.
  useEffect(() => {
    (async () => {
      const before = remembered()
      const found = await Promise.all(before.open.map(id => api(`workflows/${id}`).catch(() => null)))
      const reopened = found.filter(Boolean).map(openTab)
      setTabs(reopened)
      if (reopened.some(t => t.id === before.active)) setActive(before.active)
      setReady(true)
    })()
  }, [])
  const openIds = tabs.map(t => t.id).join()
  useEffect(() => {
    if (ready) localStorage.setItem(STORE, JSON.stringify({ open: tabs.map(t => t.id), active }))
  }, [ready, openIds, active])
  useEffect(() => { if (active === null) refreshList() }, [active, refreshList])

  // Grafana, Loki or a calendar being down does not keep anyone from editing.
  useEffect(() => {
    const read = (path, name, error, offered) => offered && api(path).then(
      found => setMonitoring(old => ({ ...old, ...(name === "events" ? { events: found.events, eventsError: Object.values(found.problems).join(" ") } : { [name]: found, [error]: "" }) })), problem => setMonitoring(old => ({ ...old, [error]: problem.message })))
    read("grafana", "rules", "error", settings.alerts)
    read("logs", "sources", "logsError", settings.logs)
    read("events", "events", "eventsError", settings.calendars.length > 0)
  }, [active])

  const loadSchemas = useCallback(() => api("schemas").then(setSchemas, () => {}), [])
  useEffect(() => { loadSchemas() }, [active, loadSchemas])
  const saveSchema = useCallback(async (name, body) => {
    const effects = await api(`schemas/${name}`, "PUT", body)
    setTabs(all => all.map(one => follow(one, name, body.content, effects.find(w => w.id === one.id))))
    await loadSchemas()
  }, [loadSchemas])

  const reconfigure = useCallback(async () => {
    Object.assign(settings, await api("config"))
    setOffer(n => n + 1)
  }, [])

  // The runs of the tab shown, every 5 s.
  const loadRuns = useCallback(async id => {
    const latest = await api(`workflows/${id}/runs`).catch(() => null)
    if (latest) setRuns(current => current.workflow === id ? Object.assign(latest, { workflow: id }) : current)
  }, [])
  useEffect(() => {
    setRuns(Object.assign([], { workflow: active }))
    if (typeof active !== "number") return
    loadRuns(active)
    const timer = setInterval(() => document.hidden || loadRuns(active), 5000)
    return () => clearInterval(timer)
  }, [active, loadRuns])

  const anyDirty = tabs.some(isDirty)
  useEffect(() => {
    if (!anyDirty) return
    const warn = event => event.preventDefault()
    addEventListener("beforeunload", warn)
    return () => removeEventListener("beforeunload", warn)
  }, [anyDirty])

  /** Saves what is on the screen, and gives its number; undefined when it is refused. Editing can go on meanwhile. */
  const save = useCallback(async (target, enabled = target.enabled) => {
    setBusy(true)
    let { id, version } = target
    const content = { name: target.name.trim(), ...fromFlow(target.nodes, target.edges) }
    try {
      let workflow
      if (isNew(target)) {
        workflow = await api("workflows", "POST", content)
        ;({ id, version } = workflow)
        views.current[id] = views.current[target.id]
        setTabs(all => all.map(one => one.id === target.id ? { ...one, id, version } : one))
        setActive(current => current === target.id ? id : current)
      }
      if (!isNew(target) || enabled) workflow = await api(`workflows/${id}`, "PUT", { ...content, version, enabled })
      patch(id, current => ({ ...savedState(workflow), errors: [], notice: null,
        ...(current.name === target.name && { name: workflow.name }) }))
      return id
    } catch (error) {
      patch(id, { errors: error.errors, notice: { text: error.message, conflict: error.status === 409 } })
    } finally {
      setBusy(false)
    }
  }, [patch])

  const insert = content => attempt(async () => {
    const workflow = await api("workflows", "POST", await content())
    setTabs(all => [...all, openTab(workflow)])
    setActive(workflow.id)
  })
  const create = () => {
    const tab = newTab()
    setTabs(all => [...all, tab])
    setActive(tab.id)
  }
  const load = file => insert(async () => parseExport(await file.text()))
  const close = target => {
    if (isDirty(target) && !confirm(t("Close “{name}” without saving?", { name: target.name }))) return
    setTabs(all => all.filter(t => t.id !== target.id))
    delete views.current[target.id]
    if (active === target.id) setActive(null)
  }
  const destroy = target => confirm(t("Delete “{name}”?", { name: target.name })) && attempt(async () => {
    if (!isNew(target)) await api(`workflows/${target.id}`, "DELETE")
    setTabs(all => all.filter(t => t.id !== target.id))
    setActive(null)
  })
  const reload = target => attempt(async () => {
    const workflow = await api(`workflows/${target.id}`)
    patch(target.id, openTab(workflow))
  })
  const retry = (id, node) => attempt(async () => {
    await api(`runs/${id}/retry`, "POST", { node })
    await loadRuns(tab.id)
  })
  const cancel = id => attempt(async () => {
    await api(`runs/${id}/cancel`, "POST")
    await loadRuns(active)
  })
  const launch = async (node, output = "") => {
    const id = isDirty(tab) ? await save(tab) : tab.id
    if (!id) return
    try {
      await api(`workflows/${id}/runs`, "POST", { node, output })
      patch(id, { errors: [], notice: null })
      await loadRuns(id)
    } catch (error) {
      patch(id, { errors: error.errors, notice: { text: error.message } })
    }
  }
  const openMenu = (x, y, from = null) => setMenu({ x, y, from })
  const families = useMemo(() => catalog(settings), [offer])
  const made = useMemo(() => readyMade(settings), [offer])
  // A cable dropped on nothing only offers what it can link.
  const fits = ({ type }) => menu?.from?.type !== "source" || Object.keys(TYPES[type].inputs).length > 0
  const offered = families.map(([title, items]) => [title, items.filter(fits)])
  const add = item => {
    const { x, y, from } = menu
    setMenu(null)
    // With a finger, the node goes after the others, and the view follows: the sheet opens over the bottom of the graph.
    const last = touch && !from && tab.nodes.reduce((a, b) => a && a.position.x >= b.position.x ? a : b, null)
    const position = last ? { x: last.position.x + 340, y: last.position.y } : flow.current?.screenToFlowPosition({ x, y }) ?? { x: 0, y: 0 }
    if (touch) flow.current?.setCenter(position.x + 144, position.y + 220, { zoom: 0.8, duration: 200 })
    patch(tab.id, t => {
      const node = { id: newId(), type: item.type, data: { value: item.value, params: {}, wait: true, off: false, collapsed: false }, selected: true, position }
      const nodes = [...t.nodes.map(n => ({ ...n, selected: false })), node]
      const cable = from && cableTo(from, node, nodes, t.edges)
      return { nodes, edges: cable && canConnect(cable, nodes, t.edges) ? [...t.edges, cable] : t.edges }
    })
  }
  const duplicate = useCallback(id => patch(id, t => {
    const copies = new Map(t.nodes.filter(n => n.selected).map(n => [n.id, newId()]))
    if (!copies.size) return {}
    return {
      nodes: [...t.nodes.map(n => ({ ...n, selected: false })), ...t.nodes.filter(n => copies.has(n.id)).map(n => ({
        id: copies.get(n.id), type: n.type, data: structuredClone(n.data), selected: true, position: { x: n.position.x + 40, y: n.position.y + 40 } }))],
      edges: [...t.edges, ...t.edges.filter(e => copies.has(e.source) && copies.has(e.target)).map(e =>
        link({ ...e, source: copies.get(e.source), target: copies.get(e.target) }))] }
  }), [patch])

  /** All the nodes from left to right. */
  const tidy = () => {
    patch(tab.id, t => {
      const places = arrange(t.nodes, t.edges, id => t.nodes.find(n => n.id === id).measured)
      return { nodes: t.nodes.map(n => ({ ...n, position: places[n.id] })) }
    })
    setTimeout(() => flow.current?.fitView({ maxZoom: 1, padding: 0.1 }), 50)
  }
  useEffect(() => {
    const onKey = event => {
      const key = event.key.toLowerCase()
      if ((event.ctrlKey || event.metaKey) && !event.altKey && tab && ["z", "y"].includes(key) && !isTyping(event.target)) { // in a text, the browser does it
        event.preventDefault()
        step(tab.id, key === "y" || event.shiftKey ? redo : undo)
      }
      if ((event.ctrlKey || event.metaKey) && key === "s") {
        event.preventDefault()
        if (tab && !busy && canSave(tab) && isDirty(tab)) save(tab)
      }
      if (!tab || !event.shiftKey || event.ctrlKey || event.metaKey || event.altKey || isTyping(event.target)) return
      if (key === "a") {
        event.preventDefault()
        const box = canvas.current.getBoundingClientRect()
        const { x, y } = pointer.current ?? { x: box.x + box.width / 2, y: box.y + box.height / 3 }
        openMenu(x, y)
      } else if (key === "d") {
        event.preventDefault()
        duplicate(tab.id)
      }
    }
    const onMute = event => {
      if (event.key.toLowerCase() !== "m" || !tab || event.shiftKey || event.ctrlKey || event.metaKey || event.altKey || isTyping(event.target)) return
      patch(tab.id, t => {
        const off = t.nodes.some(n => n.selected && !n.data.off)
        return { nodes: t.nodes.map(n => n.selected ? { ...n, data: { ...n.data, off } } : n) }
      })
    }
    addEventListener("keydown", onKey)
    addEventListener("keydown", onMute)
    return () => { removeEventListener("keydown", onKey); removeEventListener("keydown", onMute) }
  }, [tab, busy, save, duplicate, patch, step])
  useEffect(() => { setMenu(null); setMore(false) }, [active])

  const cables = useMemo(() => tab?.edges.map(e => ({
    ...e, className: `cable-${cableKind(e, tab.nodes, tab.edges)} ${e.id === aimed ? "is-aimed" : ""}`, reconnectable: "target" })), [tab?.edges, tab?.nodes, aimed])
  /** The cable under a node that can go on it. */
  const under = (node, dragged) => dragged.length > 1 ? null
    : cableUnder(canvas.current, node, new Set(tab.edges.filter(e => through(e, node, tab.nodes, tab.edges)).map(e => e.id)))

  // An empty graph has nothing to fit: without a first view, the first node added would jump to the center.
  if (tab && !tab.nodes.length) views.current[tab.id] ??= { x: 0, y: 0, zoom: 1 }
  // What a node or a cable shows comes from the last run that could reach it.
  const { reached, lastFor } = useMemo(() => {
    const known = {}, reached = id => known[id] ??= reach(id, tab.nodes, tab.edges)
    return { reached, lastFor: id => runs.find(r => r.steps.some(s => s.node_id === id) || reached(r.source).nodes.has(id)) }
  }, [tab?.nodes, tab?.edges, runs])
  const editor = useMemo(() => tab && {
    agents: settings.agents, signals: settings.signals, actions: settings.actions, monitoring, schemas, saveSchema, busy, launch,
    known: variables(tab.nodes.map(({ type, data }) => ({ type, value: data.value, params: data.params })), settings.signals, monitoring.rules), errors: tab.errors,
    lastFor, steps: Object.fromEntries(tab.nodes.map(n => [n.id, progressOf(lastFor(n.id)?.steps.filter(s => s.node_id === n.id) ?? [])])),
    counts: Object.fromEntries(tab.edges.map(e => [e.id, runs.find(r => reached(r.source).cables.has(e.id))?.passed?.[`${e.source}:${e.sourceHandle ?? ""}`] ?? 0])),
    inputs: new Set(tab.edges.flatMap(e => [e.target, `${e.target}@${e.targetHandle ?? ""}`])),
    setValue: (id, value) => patch(tab.id, t => ({
      // Another action does not have the same settings.
      nodes: t.nodes.map(n => n.id === id ? { ...n, data: { ...n.data, value, params: n.type === "action" ? {} : n.data.params } } : n),
      edges: connected(t.edges, id, t.nodes, { value }),
      errors: t.errors.filter(e => e.node !== id) })),
    become: (id, type, value) => patch(tab.id, t => ({ ...become(id, type, value, t.nodes, t.edges), errors: t.errors.filter(e => e.node !== id) })),
    setData: (id, change) => patch(tab.id, t => ({ nodes: t.nodes.map(n => n.id === id ? { ...n, data: { ...n.data, ...change } } : n),
      edges: connected(t.edges, id, t.nodes, change) })),
    cut: id => patch(tab.id, t => ({ edges: t.edges.filter(e => e.id !== id) })),
    remove: id => patch(tab.id, t => ({
      nodes: t.nodes.filter(n => n.id !== id), edges: t.edges.filter(e => e.source !== id && e.target !== id) })),
  }, [tab, runs, busy, monitoring, schemas, offer])

  const unselect = () => patch(tab.id, t => ({ nodes: t.nodes.map(n => ({ ...n, selected: false })), edges: t.edges.map(e => ({ ...e, selected: false })) }))
  const openAdd = () => {
    const box = canvas.current.getBoundingClientRect()
    openMenu(box.x + box.width / 3, box.y + 40)
  }
  // With a finger, a node is selected before it moves: elsewhere, the finger drags the view.
  const shown = useMemo(() => touch ? tab?.nodes.map(n => ({ ...n, draggable: n.selected ?? false })) : tab?.nodes, [touch, tab?.nodes])
  const chosen = touch && tab ? tab.nodes.filter(n => n.selected) : []
  const start = touch && tab?.nodes.length ? [tab.nodes.reduce((a, b) => b.position.x < a.position.x ? b : a)] : undefined
  const general = tab?.errors.filter(e => !e.node) ?? []
  const next = tab?.triggers.map(t => t.next_at).filter(Boolean).sort((a, b) => new Date(a) - new Date(b))[0]
  return (
    <div className={touch && tab ? "planner-full" : "space-y-4"}>
      {!(touch && tab) && <div role="tablist" className="tabs tabs-border overflow-x-auto flex-nowrap">
        <button role="tab" className={`tab ${active === null ? "tab-active" : ""}`} aria-selected={active === null} onClick={() => setActive(null)}>{t("All")}</button>
        {tabs.map(one => <div key={one.id} className={`tab gap-2 flex-nowrap whitespace-nowrap ${one.id === active ? "tab-active" : ""}`}>
          <button role="tab" aria-selected={one.id === active} onClick={() => setActive(one.id)}>
            {one.name || t("Unnamed")}{isDirty(one) && <span title={t("Unsaved changes")}> •</span>}</button>
          <button className="btn btn-ghost btn-xs btn-circle" aria-label={t("Close {name}", { name: one.name })} onClick={() => close(one)}>✕</button>
        </div>)}
        <button className="tab" aria-label={t("Create a workflow")} title={t("New workflow")} onClick={create}>+</button>
        <button role="tab" className={`tab gap-2 ml-auto ${active === SETTINGS ? "tab-active" : ""}`} aria-selected={active === SETTINGS} onClick={() => setActive(SETTINGS)}><Icon name="settings" />{t("Settings")}</button>
      </div>}
      {failure && <div role="alert" className="alert alert-error">{failure}</div>}
      {active === SETTINGS ? <Configure schemas={schemas} saveSchema={saveSchema} loadSchemas={loadSchemas} changed={reconfigure} /> : !tab ? <List workflows={workflows} open={open} create={create} load={load} /> : <>
        <div className={touch ? "flex items-center gap-1.5" : "flex flex-wrap items-center gap-2"}>
          {touch && <button className="btn btn-ghost btn-square" aria-label={t("Back")} onClick={() => setActive(null)}>‹</button>}
          <input className={touch ? "input flex-1 min-w-0" : "input input-sm w-64"} aria-label={t("Name of the workflow")} maxLength="80" value={tab.name}
            onChange={event => patch(tab.id, { name: event.target.value })} />
          {touch ? <button className="btn btn-square" aria-label={t("Add")} onClick={openAdd}>+</button>
            : <><button className="btn btn-sm" title={t("Shift+A")} onClick={openAdd}>{t("Add")}</button>
              <button className="btn btn-sm btn-ghost" title={t("All the nodes from left to right")} disabled={!tab.nodes.length} onClick={tidy}>{t("Tidy up")}</button>
              <button className="btn btn-sm btn-ghost btn-square" aria-label={t("Undo")} title={t("Undo (Ctrl+Z)")} disabled={!canUndo(tab)} onClick={() => step(tab.id, undo)}><Icon name="undo" /></button>
              <button className="btn btn-sm btn-ghost btn-square" aria-label={t("Redo")} title={t("Redo (Ctrl+Shift+Z)")} disabled={!canRedo(tab)} onClick={() => step(tab.id, redo)}><Icon name="redo" /></button><span className="flex-1" /></>}
          <label className="label">
            <input type="checkbox" className="toggle toggle-success toggle-sm" checked={tab.enabled} disabled={busy || !canSave(tab)}
              aria-label={t("On")} onChange={() => save(tab, !tab.enabled)} />{!touch && t("On")}</label>
          <button className={`btn btn-primary ${touch ? "btn-square" : "btn-sm"}`} aria-label={t("Save")} title={tab.nodes.length ? undefined : t("An empty workflow is not saved")} disabled={busy || !canSave(tab) || !isDirty(tab)} onClick={() => save(tab)}>{touch ? "✓" : t("Save")}</button>
          {touch ? <button className="btn btn-ghost btn-square" aria-label={t("More")} onClick={() => { unselect(); setMore(true) }}>⋮</button>
            : <><button className="btn btn-sm btn-ghost" onClick={() => exported(tab)}>{t("Export")}</button>
              <button className="btn btn-sm btn-ghost" onClick={() => destroy(tab)}>{t("Delete")}</button></>}
        </div>
        {tab.notice && <div role="alert" className="alert alert-warning">
          <span>{tab.notice.text} {general.map(e => e.text).join(" ")}</span>
          {tab.notice.conflict && <button className="btn btn-sm" onClick={() => reload(tab)}>{t("Reload")}</button>}
        </div>}
        <div ref={canvas} className={touch ? "flex-1 min-h-0" : "plan-frame h-[74vh]"}
          onPointerMove={event => { pointer.current = { x: event.clientX, y: event.clientY } }}
          onPointerLeave={() => { pointer.current = null }}
          onContextMenu={event => {
            if (isTyping(event.target)) return // the browser's menu is used to paste
            event.preventDefault()
            if (!touch) openMenu(event.clientX, event.clientY) // a long press is not a right click
          }}>
          <Editor.Provider value={editor}>
            <ReactFlow key={tab.id} nodes={shown} edges={cables} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
              onNodeDrag={(_, node, dragged) => setAimed(under(node, dragged))}
              onNodeDragStop={(_, node, dragged) => {
                const id = under(node, dragged)
                setAimed(null)
                if (id) patch(tab.id, t => {
                  const edge = t.edges.find(e => e.id === id)
                  const edges = edge && through(edge, node, t.nodes, t.edges)
                  return edges ? { edges } : {}
                }, true)
              }}
              onInit={instance => { flow.current = instance }}
              onNodesChange={changes => patch(tab.id, t => ({ nodes: changes.applyTo(t.nodes) }))}
              onEdgesChange={changes => patch(tab.id, t => ({ edges: changes.applyTo(t.edges) }))}
              isValidConnection={edge => canConnect(edge, tab.nodes, tab.edges)}
              onConnect={edge => patch(tab.id, t => canConnect(edge, t.nodes, t.edges) ? { edges: [...t.edges, link(edge)] } : {})}
              onConnectEnd={(event, { fromHandle, toHandle, toNode }) => {
                if (!fromHandle || toHandle || toNode) return
                const { clientX, clientY } = event.changedTouches?.[0] ?? event
                openMenu(clientX, clientY, { node: fromHandle.nodeId, handle: fromHandle.id, type: fromHandle.type })
              }}
              onReconnect={(old, edge) => patch(tab.id, t => {
                const others = t.edges.filter(e => e.id !== old.id)
                return canConnect(edge, t.nodes, others) ? { edges: [...others, link(edge)] } : {}
              })}
              onReconnectEnd={(_, edge, __, { toHandle }) => toHandle || patch(tab.id, t => ({ edges: t.edges.filter(e => e.id !== edge.id) }))}
              defaultViewport={views.current[tab.id]} fitView={!views.current[tab.id]} fitViewOptions={touch ? { nodes: start, maxZoom: 0.8 } : { maxZoom: 1, padding: 0.2 }}
              onMoveEnd={(_, view) => { views.current[tab.id] = view }}
              multiSelectionKeyCode="Shift" selectionKeyCode={null} panOnDrag={touch || [1]} selectionOnDrag={!touch} selectNodesOnDrag={!touch} connectionRadius={touch ? 40 : 20} selectionMode={SelectionMode.Partial} zoomOnDoubleClick={false} connectionLineType="smoothstep" attributionPosition="top-right"
              deleteKeyCode={["Delete", "Backspace", "x"]} minZoom={0.2}>
              <Background id="fine" variant={BackgroundVariant.Lines} gap={24} />
              <Background id="wide" className="grid-wide" variant={BackgroundVariant.Lines} gap={120} />
              {!touch && <Panel position="bottom-right" className="title-block"><table><tbody>
                <tr><td>{t("Workflow")}<b>{tab.name}</b></td><td>{t("Next")}<b>{next ? when(next) : "—"}</b></td><td>{t("Last run")}<b>{runs[0] ? RUNS[runs[0].status][0] : "—"}</b></td></tr>
                <tr>{Object.entries(CABLES).map(([kind, label]) => <td key={kind} className={`cable-${kind}`}><svg aria-hidden="true"><line x1="0" y1="3" x2="28" y2="3" /></svg>{label}</td>)}</tr>
              </tbody></table></Panel>}
              <Controls showInteractive={false} showZoom={!touch} fitViewOptions={{ maxZoom: 1, padding: "24px" }} />
            </ReactFlow>
          </Editor.Provider>
        </div>
        {chosen.length === 1 && <Editor.Provider value={editor}>
          <NodeSheet node={chosen[0]} close={unselect} duplicate={() => duplicate(tab.id)} />
        </Editor.Provider>}
        {touch && more && <Sheet title={tab.name} close={() => setMore(false)}>
          {next && <p>{t("Next: {time}", { time: when(next) })}</p>}
          <Runs runs={runs} cancel={cancel} retry={retry} />
          <div className="join w-full">
            <button className="btn join-item flex-1" disabled={!canUndo(tab)} onClick={() => step(tab.id, undo)}><Icon name="undo" />{t("Undo")}</button>
            <button className="btn join-item flex-1" disabled={!canRedo(tab)} onClick={() => step(tab.id, redo)}><Icon name="redo" />{t("Redo")}</button>
          </div>
          <button className="btn w-full" disabled={!tab.nodes.length} onClick={() => { setMore(false); tidy() }}>{t("Tidy up")}</button>
          <button className="btn w-full" onClick={() => exported(tab)}>{t("Export")}</button>
          <button className="btn btn-error btn-outline w-full" onClick={() => destroy(tab)}>{t("Delete the workflow")}</button>
        </Sheet>}
        {menu && <AddMenu x={menu.x} y={menu.y} families={offered} ready={made.filter(fits)} pick={add} close={() => setMenu(null)} />}
        {!touch && <Runs runs={runs} cancel={cancel} retry={retry} />}
      </>}
    </div>
  )
}
