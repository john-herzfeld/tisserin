import { Background, BackgroundVariant, Controls, NodeToolbar, Panel, Position, ReactFlow, SelectionMode } from "@xyflow/react"
import "@xyflow/react/dist/style.css"
import "./editor.css"
import { createPortal } from "react-dom"
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react"
import { api, when } from "./api.js"
import { cableUnder, edgeTypes } from "./cable.jsx"
import { arrange, become, cableKind, CABLES, calledOf, cableTo, canConnect, catalog, firstOutput, fromFlow, groupOf, inputsOf, isQuery, link, NOTE, outputsOf, reach, ready as readyMade, signature, through, toFlow, TYPES, variables } from "./graph.js"
import { drafts, dropDraft, keepDraft, withDraft } from "./drafts.js"
import { canRedo, canUndo, redo, remember, undo } from "./history.js"
import { detach, groupable, grouped, isWithin, loadGroups, newId, unfold } from "./groups.js"
import { Icon, iconOf } from "./icons.jsx"
import { AddMenu } from "./menu.jsx"
import { Editor, NodeSheet, nodeTypes } from "./nodes.jsx"
import { LineProgress, progressOf, STEPS } from "./progress.jsx"
import { exported, parseExport } from "./transfer.js"
import { settings, t } from "./settings.js"
import { Configure } from "./configure.jsx"
import { Home, Uses } from "./home.jsx"
import { Sheet, useTouch } from "./touch.jsx"

const RUNS = { running: [t("Running"), "badge-info"], done: [t("Done"), "badge-success"],
  failed: [t("Failed"), "badge-error"], cancelled: [t("Cancelled"), "badge-warning"] }
// Done at once, by Tisserin itself: only their failures are worth a line.
const INSIDE = ["union", "filter", "group", "foreach", "collect", "if", "math", "bool", "keyvalue", "tojson", "preview", "out", "split", "strip", "replace", "contains", "length", "count"]
const OUTSIDE = ["agent", "action", "http", "logs", "metric", "call"] // may work the next time
const STORE = "tisserin", SETTINGS = "settings"
const isTyping = target => target instanceof Element && target.closest("input, textarea, select")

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
/** A group is edited like a workflow, except that nothing runs it from there. */
const groupTab = group => ({ ...openTab({ ...group, id: `group-${group.id}`, enabled: false, triggers: [] }), group: group.id })
const isNew = tab => typeof tab.id !== "number" && !tab.group
/** Started by other workflows: it has no switch. */
const isCalled = tab => tab.nodes.some(n => n.type === "in")
const isDirty = tab => signature(tab.name.trim(), tab) !== tab.saved && !(isNew(tab) && !tab.nodes.length)
const canSave = tab => tab.nodes.length > 0 && !!tab.name.trim()
/** Saved by itself once it has a name of its own. Not a group, which would change all the workflows that link it, nor what was also changed elsewhere. */
const savesItself = tab => !tab.group && canSave(tab) && !(isNew(tab) && tab.name.trim() === t("New workflow")) && !tab.notice?.conflict && !tab.nodes.some(n => n.dragging || n.resizing) && isDirty(tab)

/** A tab once a shared schema or prompt was saved: the server changed the workflow in the same way. */
function follow(tab, kind, name, content, effect) {
  const nodes = tab.nodes.map(n => {
    const data = { ...n.data, ...n.type === kind && n.data.params[kind] === name && { value: content }, ...effect?.nodes[n.id] }
    return { ...n, data }
  })
  const next = { ...tab, nodes, version: effect?.version ?? tab.version }
  return isDirty(tab) ? next : { ...next, saved: signature(next.name, next) }
}

/** The cables, without those of a socket this change removes. */
function connected(edges, id, nodes, change) {
  const node = nodes.find(n => n.id === id)
  if (!node || change.value === undefined && !((isQuery(node.type) || node.type === "http") && change.params)) return edges
  const inputs = inputsOf({ ...node, data: { ...node.data, ...change } }), outputs = outputsOf(node.type, change.value ?? node.data.value)
  return edges.filter(e => (e.target !== id || (e.targetHandle ?? "") in inputs) && (e.source !== id || (e.sourceHandle ?? "") in outputs))
}

/** What was on the screen at the last visit. */
function remembered() {
  try {
    const { active } = JSON.parse(localStorage.getItem(STORE))
    return Number.isInteger(active) || /^(group|new)-/.test(active) ? active : null
  } catch {
    return null
  }
}

/** Above the nodes chosen: what can be done with them together. */
function GroupBar({ nodes, save, busy }) {
  const [naming, setNaming] = useState(false), key = nodes.map(n => n.id).join()
  useEffect(() => setNaming(false), [key])
  return <NodeToolbar nodeId={nodes.map(n => n.id)} isVisible position={Position.Top} offset={14}>
    {naming ? <form className="group-bar" onKeyDown={event => event.key === "Escape" && setNaming(false)} onSubmit={event => { event.preventDefault(); save(event.target.elements.namedItem("name").value.trim()) }}>
      <input autoFocus required name="name" pattern=".*\S.*" maxLength="80" className="input input-sm w-52" aria-label={t("Name of the group")} placeholder={t("Name of the group")} />
      <button className="btn btn-sm btn-primary" disabled={busy}>{t("Save")}</button>
    </form> : <div className="group-bar"><button className="btn btn-sm btn-ghost" title={t("Save them to use them elsewhere")} onClick={() => setNaming(true)}><Icon name="group" />{t("Group")}</button></div>}
  </NodeToolbar>
}

async function fetchTab(id) {
  if (typeof id === "number") return openTab(await api(`workflows/${id}`))
  await loadGroups()
  const group = groupOf(id.slice("group-".length))
  if (!group) throw new Error(t("This group no longer exists."))
  return groupTab(group)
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

/** offer: only there to draw it again when the names may have changed. */
const Runs = memo(function Runs({ runs, cancel, retry }) {
  const [shown, setShown] = useState(null) // { run, key }
  const [opened, setOpened] = useState(null) // the node whose steps are listed one by one
  const step = shown && runs.find(r => r.id === shown.run)?.steps.find(s => s.key === shown.key)
  const name = ({ type, value }) => type === "agent" ? settings.agents.find(a => a.slug === value)?.name ?? value
    : type === "action" ? settings.actions.find(a => a.name === value)?.label ?? value : type === "call" ? calledOf(value)?.name ?? t("Removed") : type === "tojson" || TYPES[type].family === "text" ? TYPES[type].label : `${TYPES[type].label} ${value}`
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
              if (progress.total === 1) return <span key={node} className="inline-flex items-center gap-2">{one(run, steps[0], <><Icon name={iconOf(steps[0].type, steps[0].value)} className="size-3.5 inline mr-1" />{name(steps[0])}</>)}{again(run, node, steps[0], progress.failed)}</span>
              return <span key={node} className={isOpen ? "w-full" : ""}>
                <span className="inline-flex items-center gap-2"><button className="link" aria-expanded={isOpen} onClick={() => setOpened(isOpen ? null : group)}><Icon name={iconOf(steps[0].type, steps[0].value)} className="size-3.5 inline mr-1" />{name(steps[0])}</button><LineProgress of={progress} />{again(run, node, steps[0], progress.failed)}</span>
                {isOpen && <span className="flex flex-wrap gap-x-4 gap-y-1 py-1">{steps.map(s => one(run, s, s.key.split("~").slice(1).join("~") || name(s)))}</span>}</span>
            })}</div></td>
            <td>{run.status === "running" && <button className="btn btn-xs" onClick={() => cancel(run.id)}>{t("Cancel")}</button>}</td>
          </tr>)}</tbody>
        </table></div>}
      {step && <Step run={shown.run} step={step} name={name(step)} close={() => setShown(null)} />}
    </div></div>
  )
})

/** The same object as before while what it holds is the same. */
function useSame(value) {
  const kept = useRef(value)
  if (kept.current !== value && JSON.stringify(kept.current) !== JSON.stringify(value)) kept.current = value
  return kept.current
}

export function App() {
  const [tabs, setTabs] = useState([])
  const [active, setActive] = useState(null) // null: the list; SETTINGS: the settings
  const [offer, setOffer] = useState(0) // goes up when the settings change what the editor offers
  const [home, setHome] = useState(null)
  const [page, setPage] = useState(0) // of the first page's list
  const [lost, setLost] = useState("") // why the first page could not be read again
  const [runs, setRuns] = useState([])
  const [monitoring, setMonitoring] = useState({ rules: [], sources: [], events: [], workflows: [], error: "", logsError: "", eventsError: "" })
  const [shared, setShared] = useState({ schema: [], prompt: [] }) // what workflows share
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

  const loadHome = useCallback(() => api("home").then(found => { setHome(found); setLost("") }, error => setLost(error.message)), [])
  const open = useCallback(id => attempt(async () => {
    if (!tabs.some(t => t.id === id)) {
      const found = await fetchTab(id)
      setTabs(all => all.some(t => t.id === id) ? all : [...all, found])
    }
    setActive(id)
  }), [attempt, tabs])

  const saving = useRef({ last: Promise.resolve(), made: new Map(), versions: new Map(), tried: new Map() }) // made: the number of those that were new
  const drafted = useRef(new Set()) // the tabs whose draft is in the browser
  const openRef = useRef(open)
  openRef.current = open
  // Opens what was on the screen at the last visit, and what is not saved.
  useEffect(() => {
    (async () => {
      const before = remembered()
      await loadGroups().catch(() => {})
      setOffer(n => n + 1)
      const kept = drafts()
      const found = await Promise.all([...new Set([...before && !(String(before).startsWith("new-") && !kept.has(before)) ? [before] : [], ...kept.keys()])].map(async id => {
        const draft = kept.get(id), isLocal = typeof id === "string" && id.startsWith("new-")
        try {
          const tab = isLocal ? { ...newTab(), id } : await fetchTab(id)
          return draft ? withDraft(tab, draft) : tab
        } catch (error) {
          return draft && error.status === 404 ? withDraft(newTab(), { ...draft, version: 0 }) : null // deleted meanwhile: a new one
        }
      }))
      const reopened = found.filter(Boolean)
      drafted.current = new Set(kept.keys().filter(id => reopened.some(t => t.id === id)))
      setTabs(reopened)
      if (reopened.some(t => t.id === before)) setActive(before)
      setReady(true)
      const asked = Number(sessionStorage.getItem("open")) // the address of a workflow, in a message
      sessionStorage.removeItem("open")
      if (asked) openRef.current(asked)
    })()
  }, [])
  // What is not saved is kept in the browser, after a short pause.
  useEffect(() => {
    if (!ready) return
    const timer = setTimeout(() => {
      const unsaved = tabs.filter(isDirty)
      unsaved.forEach(keepDraft)
      for (const id of drafted.current) if (!unsaved.some(t => t.id === id)) dropDraft(id)
      drafted.current = new Set(unsaved.map(t => t.id))
    }, 400)
    return () => clearTimeout(timer)
  }, [ready, tabs])
  useEffect(() => {
    if (ready) localStorage.setItem(STORE, JSON.stringify({ active }))
  }, [ready, active])
  // Once left, only what is not saved stays: the rest is read again when it is opened.
  useEffect(() => {
    if (!ready || busy || tabs.every(one => one.id === active || isDirty(one))) return
    setTabs(all => all.filter(one => one.id === active || isDirty(one)))
    if (active === null) loadHome()
  }, [ready, busy, tabs, active, loadHome])
  useEffect(() => {
    if (active !== null) return
    loadHome()
    const timer = setInterval(() => document.hidden || loadHome(), 5000)
    return () => clearInterval(timer)
  }, [active, loadHome])

  // Grafana, Loki or a calendar being down does not keep anyone from editing.
  useEffect(() => {
    const read = (path, name, error, offered) => offered && api(path).then(
      found => setMonitoring(old => ({ ...old, ...(name === "events" ? { events: found.events, eventsError: Object.values(found.problems).join(" ") } : { [name]: found, [error]: "" }) })), problem => setMonitoring(old => ({ ...old, [error]: problem.message })))
    read("grafana", "rules", "error", settings.alerts)
    read("workflows", "workflows", "workflowsError", active !== null)
    read("logs", "sources", "logsError", settings.logs)
    read("events", "events", "eventsError", settings.calendars.length > 0)
  }, [active])

  const loadShared = useCallback(() => Promise.all([api("schemas"), api("prompts")]).then(([schema, prompt]) => setShared({ schema, prompt }), () => {}), [])
  useEffect(() => { loadShared() }, [active, loadShared])
  const saveShared = useCallback(async (kind, name, body) => {
    const effects = await api(`${kind}s/${name}`, "PUT", body)
    setTabs(all => all.map(one => follow(one, kind, name, body.content, effects.find(w => w.id === one.id))))
    await loadShared()
  }, [loadShared])

  const reconfigure = useCallback(async () => {
    Object.assign(settings, await api("config"))
    setOffer(n => n + 1)
  }, [])

  // The runs of the tab shown, every 5 s.
  const loadRuns = useCallback(async id => {
    const latest = await api(`workflows/${id}/runs`).catch(() => null)
    if (latest) setRuns(current => current.workflow !== id || JSON.stringify(current) === JSON.stringify(latest) ? current : Object.assign(latest, { workflow: id }))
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

  const readGroups = useCallback(async () => { await loadGroups(); setOffer(n => n + 1) }, [])
  /** In all the workflows that link it: those that are open, and have nothing to save, are read again. */
  const saveGroup = async target => {
    setBusy(true)
    try {
      const number = target.group
      await api(`groups/${number}`, "PUT", { name: target.name.trim(), version: target.version, ...fromFlow(target.nodes, target.edges) })
      await readGroups()
      const { version, saved } = groupTab(groupOf(String(number)))
      patch(target.id, { version, saved, errors: [], notice: null })
      const stale = tabs.filter(one => !one.group && !isNew(one) && !isDirty(one) && one.nodes.some(n => n.type === "linked" && n.data.value === String(number)))
      const again = await Promise.all(stale.map(one => fetchTab(one.id).catch(() => null)))
      setTabs(all => all.map(one => { const found = again.find(a => a?.id === one.id); return found && !isDirty(one) ? { ...one, ...found } : one }))
    } catch (error) {
      patch(target.id, { errors: [], notice: { text: error.message, conflict: error.status === 409 } })
    } finally {
      setBusy(false)
    }
  }
  /** Saves what is on the screen, and gives its number; undefined when it is refused. Editing can go on meanwhile. */
  const save = useCallback((target, enabled = target.enabled, quiet = false) => {
    if (target.group) return saveGroupRef.current(target)
    if (!quiet) setBusy(true)
    // One at a time: each one starts from the version the one before made.
    return saving.current.last = saving.current.last.then(() => saveNow(target, enabled, quiet))
  }, [])
  const saveNow = async (target, enabled, quiet) => {
    const { made, versions } = saving.current, isMade = isNew(target) && !made.has(target.id)
    let id = made.get(target.id) ?? target.id, version = Math.max(target.version, versions.get(id) ?? 0)
    const content = { name: target.name.trim(), ...fromFlow(target.nodes, target.edges) }
    try {
      let workflow
      if (isMade) {
        workflow = await api("workflows", "POST", content)
        ;({ id, version } = workflow)
        made.set(target.id, id)
        versions.set(id, version)
        views.current[id] = views.current[target.id]
        setTabs(all => all.map(one => one.id === target.id ? { ...one, id, version, key: target.id } : one))
        setActive(current => current === target.id ? id : current)
      }
      if (!isMade || enabled) workflow = await api(`workflows/${id}`, "PUT", { ...content, version, enabled })
      versions.set(id, workflow.version)
      patch(id, current => ({ ...savedState(workflow), errors: [], notice: null,
        ...(!quiet && current.name === target.name && { name: workflow.name }) }))
      if (isCalled(target) || calledOf(String(id)) || target.nodes.some(n => n.type === "call")) await readGroups().catch(() => {})
      return id
    } catch (error) {
      // By itself, only what is worth stopping for: a workflow that is on and not complete yet waits, with its dot.
      if (!quiet || [400, 409].includes(error.status)) patch(id, { errors: error.errors, notice: { text: error.message, conflict: error.status === 409 } })
      else if (!error.status || error.status >= 500) setTimeout(() => { saving.current.tried.delete(id); setTabs(all => [...all]) }, 5000) // the server is away: later
    } finally {
      if (!quiet) setBusy(false)
    }
  }

  useEffect(() => {
    if (!ready || busy) return
    const timer = setTimeout(() => tabs.filter(savesItself).forEach(tab => {
      const content = signature(tab.name.trim(), tab), { tried } = saving.current
      if (tried.get(tab.id) === content) return // refused: not again until it changes
      tried.set(tab.id, content)
      save(tab, tab.enabled, true)
    }), 1000)
    return () => clearTimeout(timer)
  }, [ready, busy, tabs, save])
  const saveGroupRef = useRef(saveGroup)
  saveGroupRef.current = saveGroup
  /** The nodes chosen become a group, and its link takes their place. */
  const group = async (chosen, name) => {
    setBusy(true)
    await attempt(async () => {
      const { content, link } = grouped(tab.nodes, tab.edges, chosen)
      const { id } = await api("groups", "POST", { name, ...content })
      await readGroups()
      patch(tab.id, link(id))
    })
    setBusy(false)
  }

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
  const discard = id => confirm(t("Discard what is not saved in “{name}”?", { name: tabs.find(one => one.id === id).name })) && setTabs(all => all.filter(one => one.id !== id))
  const destroy = target => confirm(t("Delete “{name}”?", { name: target.name })) && attempt(async () => {
    if (target.group) { await api(`groups/${target.group}`, "DELETE"); await readGroups() }
    else if (!isNew(target)) { await api(`workflows/${target.id}`, "DELETE"); await readGroups() }
    setTabs(all => all.filter(t => t.id !== target.id))
    setActive(null)
  })
  const reload = target => attempt(async () => {
    patch(target.id, await fetchTab(target.id))
    setOffer(n => n + 1)
  })
  const retry = useCallback((id, node) => attempt(async () => {
    await api(`runs/${id}/retry`, "POST", { node })
    await loadRuns(active)
  }), [attempt, loadRuns, active])
  const act = async action => {
    setBusy(true)
    await attempt(action)
    setBusy(false)
    await loadHome()
  }
  /** On or off, from the first page. What is being edited in its tab stays there. */
  const turn = ({ id }) => act(async () => {
    const { name, version, enabled, graph, layout } = await api(`workflows/${id}`)
    try {
      const saved = await api(`workflows/${id}`, "PUT", { name, version, enabled: !enabled, graph, layout })
      setTabs(all => all.map(one => one.id !== id ? one : { ...one, enabled: saved.enabled, triggers: saved.triggers, ...one.version === version && { version: saved.version } }))
    } catch (error) {
      throw new Error([`${name}: ${error.message}`, ...error.errors.map(e => e.text ?? e)].join(" "))
    }
  })
  const retryAll = run => act(() => Promise.all(run.nodes.map(node => api(`runs/${run.id}/retry`, "POST", { node }))))
  const cancel = useCallback(id => attempt(async () => {
    await api(`runs/${id}/cancel`, "POST")
    await loadRuns(active)
  }), [attempt, loadRuns, active])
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
  const launchRef = useRef(launch)
  launchRef.current = launch
  const openMenu = (x, y, from = null) => setMenu({ x, y, from })
  const families = useMemo(() => catalog(settings, !!tab?.group, tab?.id), [offer, tab?.id])
  const made = useMemo(() => readyMade(settings).filter(item => !tab?.group || TYPES[item.type].family !== "trigger"), [offer, !!tab?.group])
  // A cable dropped on nothing only offers what it can link.
  const fits = ({ type, value }) => !menu?.from || (menu.from.type === "source" ? type === "tojson" || Object.keys(inputsOf({ type, data: { value } })).length > 0 : firstOutput(type, value) !== undefined)
  const offered = families.map(([title, items]) => [title, items.filter(fits)])
  const add = item => {
    const { x, y, from } = menu
    setMenu(null)
    // With a finger, the node goes after the others, and the view follows: the sheet opens over the bottom of the graph.
    const last = touch && !from && tab.nodes.reduce((a, b) => a && a.position.x >= b.position.x ? a : b, null)
    const position = last ? { x: last.position.x + 340, y: last.position.y } : flow.current?.screenToFlowPosition({ x, y }) ?? { x: 0, y: 0 }
    if (touch) flow.current?.setCenter(position.x + 144, position.y + 220, { zoom: 0.8, duration: 200 })
    patch(tab.id, t => {
      const node = { id: newId(), type: item.type, data: { value: item.value, params: {}, wait: true, off: false, collapsed: false }, selected: true, position, ...item.type === "note" && { ...NOTE, zIndex: -1 } }
      if (item.copied) return detach([...t.nodes, node], t.edges, n => n.id === node.id)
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
        id: copies.get(n.id), type: n.type, data: structuredClone(n.data), ...n.type === "note" && { width: n.width, height: n.height, zIndex: -1 }, selected: true, position: { x: n.position.x + 40, y: n.position.y + 40 } }))],
      edges: [...t.edges, ...t.edges.filter(e => copies.has(e.source) && copies.has(e.target)).map(e =>
        link({ ...e, source: copies.get(e.source), target: copies.get(e.target) }))] }
  }), [patch])

  /** All the nodes from left to right. */
  const tidy = () => {
    patch(tab.id, t => {
      const placed = t.nodes.filter(n => n.type !== "note"), places = arrange(placed, t.edges, id => t.nodes.find(n => n.id === id).measured)
      // A note follows the node it is next to.
      const far = (a, b) => Math.hypot(a.position.x - b.position.x, a.position.y - b.position.y)
      const followed = note => { const near = placed.reduce((a, b) => a && far(a, note) <= far(b, note) ? a : b, null)
        return near ? { x: note.position.x + places[near.id].x - near.position.x, y: note.position.y + places[near.id].y - near.position.y } : note.position }
      return { nodes: t.nodes.map(n => ({ ...n, position: places[n.id] ?? followed(n) })) }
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
        return { nodes: t.nodes.map(n => n.selected && n.type !== "note" ? { ...n, data: { ...n.data, off } } : n) }
      })
    }
    addEventListener("keydown", onKey)
    addEventListener("keydown", onMute)
    return () => { removeEventListener("keydown", onKey); removeEventListener("keydown", onMute) }
  }, [tab, busy, save, duplicate, patch, step])
  useEffect(() => { setMenu(null); setMore(false) }, [tab?.key ?? active])

  const drawn = useRef([]) // the cables as they were: those that did not change stay the same objects
  const cables = useMemo(() => {
    const before = new Map(drawn.current.map(c => [c.of, c.cable]))
    const next = tab?.edges.map(e => {
      const className = `cable-${cableKind(e, tab.nodes, tab.edges)} ${e.id === aimed ? "is-aimed" : ""}`, old = before.get(e)
      return { of: e, cable: old?.className === className ? old : { ...e, className, reconnectable: "target" } }
    }) ?? []
    if (next.length !== drawn.current.length || next.some((c, i) => c.cable !== drawn.current[i].cable)) drawn.current = next
    return drawn.current
  }, [tab?.edges, tab?.nodes, aimed])
  const cableList = useMemo(() => cables.map(c => c.cable), [cables])
  /** The cable under a node that can go on it. */
  const under = (node, dragged) => dragged.length > 1 ? null
    : cableUnder(canvas.current, node, new Set(tab.edges.filter(e => through(e, node, tab.nodes, tab.edges)).map(e => e.id)))

  // An empty graph has nothing to fit: without a first view, the first node added would jump to the center.
  if (tab && !tab.nodes.length) views.current[tab.id] ??= { x: 0, y: 0, zoom: 1 }
  // What the runs and the cards depend on: neither the places of the nodes nor their texts, so that moving or typing only draws one node again.
  const shape = tab && JSON.stringify([tab.nodes.map(({ id, type, data }) => [id, type, data.off, ["linked", "call", "collect"].includes(type) && data.value]), tab.edges.map(e => e.id)])
  const known = useSame(tab && variables(tab.nodes.map(({ type, data }) => ({ type, value: data.value, params: data.params })), settings.signals, monitoring.rules))
  const errors = useSame(tab?.errors)
  // What a node or a cable shows comes from the last run that could reach it.
  const { passed, lastFor } = useMemo(() => {
    const flat = tab && unfold(tab.nodes, tab.edges) // the nodes of a run are those the groups hold
    const known = {}, reached = id => known[id] ??= reach(id, flat.nodes, flat.edges)
    const passed = (id, cables = flat.edges.filter(e => e.via.includes(id)), run = runs.find(r => cables.some(c => reached(r.source).cables.has(c.id)))) =>
      [...new Set(cables.map(c => `${c.source}:${c.sourceHandle ?? ""}`))].reduce((sum, from) => sum + (run?.passed?.[from] ?? 0), 0)
    return { passed, lastFor: id => runs.find(r => r.steps.some(s => isWithin(s.node_id, id)) || [...reached(r.source).nodes].some(n => isWithin(n, id))) }
  }, [shape, runs, offer])
  const editor = useMemo(() => tab && {
    own: tab.id, inGroup: !!tab.group, openGroup: value => openRef.current(`group-${value}`), openWorkflow: value => openRef.current(Number(value)), unlink: id => patch(tab.id, t => detach(t.nodes, t.edges, n => n.id === id)), agents: settings.agents, signals: settings.signals, actions: settings.actions, monitoring, shared, saveShared, busy, launch: (...args) => launchRef.current(...args),
    // By the first of its outputs that leads somewhere.
    leaves: (id, type, value) => Object.keys(outputsOf(type, value)).find(o => tab.edges.some(e => e.source === id && (e.sourceHandle ?? "") === o)) ?? firstOutput(type, value),
    known, errors,
    lastFor, steps: Object.fromEntries(tab.nodes.map(n => [n.id, progressOf(lastFor(n.id)?.steps.filter(s => isWithin(s.node_id, n.id)) ?? [])])),
    counts: Object.fromEntries(tab.edges.map(e => [e.id, passed(e.id)])),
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
  }, [tab?.id, shape, known, errors, passed, lastFor, busy, monitoring, shared, saveShared, offer, patch])

  const unselect = () => patch(tab.id, t => ({ nodes: t.nodes.map(n => ({ ...n, selected: false })), edges: t.edges.map(e => ({ ...e, selected: false })) }))
  const openAdd = () => {
    const box = canvas.current.getBoundingClientRect()
    openMenu(box.x + box.width / 3, box.y + 40)
  }
  // With a finger, a node is selected before it moves: elsewhere, the finger drags the view.
  const shown = useMemo(() => touch ? tab?.nodes.map(n => ({ ...n, draggable: n.selected ?? false })) : tab?.nodes, [touch, tab?.nodes])
  const chosen = touch && tab ? tab.nodes.filter(n => n.selected) : []
  const start = touch && tab?.nodes.length ? [tab.nodes.reduce((a, b) => b.position.x < a.position.x ? b : a)] : undefined
  const together = !touch && tab && !tab.group ? groupable(tab.nodes, tab.edges) : null, called = !!tab && !tab.group && isCalled(tab), uses = (tab?.group ? groupOf(String(tab.group)) : tab && calledOf(String(tab.id)))?.workflows ?? []
  const general = tab?.errors.filter(e => !e.node) ?? []
  const next = tab?.triggers.map(t => t.next_at).filter(Boolean).sort((a, b) => new Date(a) - new Date(b))[0]
  // On the first page: what is about to save itself is not worth a word.
  const unsaved = active === null ? tabs.filter(one => isDirty(one) && !(savesItself(one) && saving.current.tried.get(one.id) !== signature(one.name.trim(), one))).map(one => ({ key: one.id, id: one.group ?? one.id, group: !!one.group, name: one.name || t("Unnamed"),
    starts: one.nodes.filter(n => n.type === "in" || TYPES[n.type].family === "trigger").map(n => ({ type: n.type, value: n.data.value })) })) : []
  return (
    <div className={touch && tab ? "planner-full" : "space-y-4"}>
      {!(touch && tab) && <header className="app-bar"><img src="icon.svg" alt="" className="size-6" /><b>Tisserin</b><nav>
        <button aria-current={active === SETTINGS ? undefined : "page"} onClick={() => setActive(null)}><Icon name="workflow" />Workflows</button>
        <button aria-current={active === SETTINGS ? "page" : undefined} onClick={() => setActive(SETTINGS)}><Icon name="settings" />{t("Settings")}</button></nav></header>}
      {failure && <div role="alert" className="alert alert-error">{failure}</div>}
      {active === SETTINGS ? <Configure shared={shared} saveShared={saveShared} loadShared={loadShared} changed={reconfigure} /> : !tab ? <Home found={home} problem={lost} busy={busy} open={open} create={create} load={load} unsaved={unsaved} discard={discard} page={page} setPage={setPage} turn={turn} retry={retryAll} /> : <>
        <div className={touch ? "flex items-center gap-1.5" : "flex flex-wrap items-center gap-2"}>
          {<button className={`btn btn-ghost btn-square ${touch ? "" : "btn-sm"}`} aria-label={t("Back")} onClick={() => setActive(null)}>‹</button>}
          <input className={touch ? "input flex-1 min-w-0" : "input input-sm w-64"} aria-label={tab.group ? t("Name of the group") : t("Name of the workflow")} maxLength="80" value={tab.name}
            onChange={event => patch(tab.id, { name: event.target.value })} />
          {isDirty(tab) && <span title={t("Unsaved changes")}>•</span>}
          {touch ? <button className="btn btn-square" aria-label={t("Add")} onClick={openAdd}>+</button>
            : <><button className="btn btn-sm" title={t("Shift+A")} onClick={openAdd}><Icon name="add" />{t("Add")}</button>
              <button className="btn btn-sm btn-ghost btn-square" aria-label={t("Tidy up")} title={t("Tidy up")} disabled={!tab.nodes.length} onClick={tidy}><Icon name="tidy" /></button>
              <button className="btn btn-sm btn-ghost btn-square" aria-label={t("Undo")} title={t("Undo (Ctrl+Z)")} disabled={!canUndo(tab)} onClick={() => step(tab.id, undo)}><Icon name="undo" /></button>
              <button className="btn btn-sm btn-ghost btn-square" aria-label={t("Redo")} title={t("Redo (Ctrl+Shift+Z)")} disabled={!canRedo(tab)} onClick={() => step(tab.id, redo)}><Icon name="redo" /></button><span className="flex-1" /></>}
          {tab.group || called ? <Uses names={uses} /> : <label className="label">
            <input type="checkbox" className="toggle toggle-success toggle-sm" checked={tab.enabled} disabled={busy || !canSave(tab)}
              aria-label={t("On")} onChange={() => save(tab, !tab.enabled)} />{!touch && t("On")}</label>}
          <button className={`btn btn-primary ${touch ? "btn-square" : "btn-sm"}`} aria-label={t("Save")} title={tab.nodes.length ? undefined : t("An empty workflow is not saved")} disabled={busy || !canSave(tab) || !isDirty(tab)} onClick={() => save(tab)}>{touch ? "✓" : t("Save")}</button>
          {touch ? <button className="btn btn-ghost btn-square" aria-label={t("More")} onClick={() => { unselect(); setMore(true) }}>⋮</button>
            : <>{!tab.group && <button className="btn btn-sm btn-ghost btn-square" aria-label={t("Export")} title={t("Export")} onClick={() => exported(tab)}><Icon name="download" /></button>}
              <button className="btn btn-sm btn-ghost btn-square" aria-label={t("Delete")} title={t("Delete")} disabled={uses.length > 0} onClick={() => destroy(tab)}><Icon name="trash" /></button></>}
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
            <ReactFlow key={tab.key ?? tab.id} nodes={shown} edges={cableList} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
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
                {!tab.group && <tr><td>{t("Workflow")}<b>{tab.name}</b></td><td>{t("Next")}<b>{next ? when(next) : "—"}</b></td><td>{t("Last run")}<b>{runs[0] ? RUNS[runs[0].status][0] : "—"}</b></td></tr>}
                <tr>{Object.entries(CABLES).map(([kind, label]) => <td key={kind} className={`cable-${kind}`}><svg aria-hidden="true"><line x1="0" y1="3" x2="28" y2="3" /></svg>{label}</td>)}</tr>
              </tbody></table></Panel>}
              {together && <GroupBar nodes={together} busy={busy} save={name => group(together, name)} />}
              <Controls showInteractive={false} showZoom={!touch} fitViewOptions={{ maxZoom: 1, padding: "24px" }} />
            </ReactFlow>
          </Editor.Provider>
        </div>
        {chosen.length === 1 && <Editor.Provider value={editor}>
          <NodeSheet node={chosen[0]} close={unselect} duplicate={() => duplicate(tab.id)} />
        </Editor.Provider>}
        {touch && more && <Sheet title={tab.name} close={() => setMore(false)}>
          {next && <p>{t("Next: {time}", { time: when(next) })}</p>}
          {!tab.group && <Runs offer={offer} runs={runs} cancel={cancel} retry={retry} />}
          <div className="join w-full">
            <button className="btn join-item flex-1" disabled={!canUndo(tab)} onClick={() => step(tab.id, undo)}><Icon name="undo" />{t("Undo")}</button>
            <button className="btn join-item flex-1" disabled={!canRedo(tab)} onClick={() => step(tab.id, redo)}><Icon name="redo" />{t("Redo")}</button>
          </div>
          <button className="btn w-full" disabled={!tab.nodes.length} onClick={() => { setMore(false); tidy() }}><Icon name="tidy" />{t("Tidy up")}</button>
          {!tab.group && <button className="btn w-full" onClick={() => exported(tab)}><Icon name="download" />{t("Export")}</button>}
          <button className="btn btn-error btn-outline w-full" disabled={uses.length > 0} onClick={() => destroy(tab)}><Icon name="trash" />{tab.group ? t("Delete the group") : t("Delete the workflow")}</button>
        </Sheet>}
        {menu && <AddMenu x={menu.x} y={menu.y} families={offered} ready={made.filter(fits)} pick={add} close={() => setMenu(null)} />}
        {!touch && !tab.group && <Runs offer={offer} runs={runs} cancel={cancel} retry={retry} />}
      </>}
    </div>
  )
}
