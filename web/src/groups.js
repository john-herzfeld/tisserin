// Groups: made from chosen nodes, put back as their nodes, and read through as the engine does (assembled() in graph.py).
import { api } from "./api.js"
import { familyOf, fromFlow, groupOf, inputsOf, isSetting, link, outputsOf, toFlow } from "./graph.js"
import { settings, t } from "./settings.js"

// Not randomUUID, which browsers only offer over https or on localhost.
export const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(4)), byte => byte.toString(16).padStart(2, "0")).join("")

const INSIDE = "--"
export const isWithin = (id, node) => id === node || id.startsWith(node + INSIDE)
/** And the workflows that can be called. */
export const loadGroups = async () => { [settings.groups, settings.calls] = await Promise.all([api("groups"), api("calls")]) }

/** The nodes and the cables with those of the groups in place of their link. via: the cables drawn that each one follows. */
export function unfold(nodes, edges, which = () => true) {
  const linked = nodes.filter(n => n.type === "linked" && groupOf(n.data.value) && which(n)), ids = new Set(linked.map(n => n.id))
  const found = nodes.filter(n => !ids.has(n.id)), doors = []
  let cables = []
  for (const node of linked) {
    const held = toFlow(groupOf(node.data.value)), own = id => node.id + INSIDE + id
    const inner = held.nodes.filter(n => !["input", "output"].includes(n.type))
    const [left, top] = ["x", "y"].map(axis => Math.min(...inner.map(n => n.position[axis])))
    doors.push(...held.nodes.filter(n => !inner.includes(n)).map(n => own(n.id)))
    found.push(...inner.map(n => ({ ...n, id: own(n.id), data: { ...n.data, off: n.data.off || node.data.off }, position: { x: n.position.x - left + node.position.x, y: n.position.y - top + node.position.y } })))
    cables.push(...held.edges.map(e => ({ ...link({ ...e, source: own(e.source), target: own(e.target) }), via: [] })))
  }
  cables.push(...edges.map(e => ({ ...link({ source: ids.has(e.source) ? e.source + INSIDE + e.sourceHandle : e.source, sourceHandle: ids.has(e.source) ? null : e.sourceHandle,
    target: ids.has(e.target) ? e.target + INSIDE + e.targetHandle : e.target, targetHandle: ids.has(e.target) ? null : e.targetHandle }), via: [e.id] })))
  for (const door of doors) {
    const into = cables.filter(e => e.target === door)
    cables = cables.filter(e => e.target !== door).flatMap(e => e.source !== door ? [e]
      : into.map(i => ({ ...link({ source: i.source, sourceHandle: i.sourceHandle, target: e.target, targetHandle: e.targetHandle }), via: [...i.via, ...e.via] })))
  }
  return { nodes: found, edges: cables }
}

/** The nodes of a linked group instead of it, for good. */
export function detach(nodes, edges, chosen) {
  const { nodes: all, edges: cables } = unfold(nodes, edges, chosen), before = new Set(nodes.map(n => n.id)), ids = new Map()
  const name = id => before.has(id) ? id : ids.get(id) ?? ids.set(id, newId()).get(id)
  return { nodes: all.map(n => before.has(n.id) ? { ...n, selected: false } : { ...n, id: name(n.id), selected: true }),
    edges: cables.map(e => link({ ...e, source: name(e.source), target: name(e.target) })) }
}

const isTrigger = n => familyOf(n.type) === "trigger"
/** The chosen nodes that can make a group: a trigger stays outside. null when they cannot. */
export function groupable(nodes, edges) {
  const chosen = nodes.filter(n => n.selected && !isTrigger(n)), ids = new Set(chosen.map(n => n.id))
  if (chosen.filter(n => n.type !== "note").length < 2 || chosen.some(n => ["linked", "input", "output", "in", "out", "call"].includes(n.type))) return null
  // A cable that leaves the group must not come back to it.
  const seen = new Set(edges.filter(e => ids.has(e.source) && !ids.has(e.target)).map(e => e.target))
  for (const id of seen) for (const e of edges) if (e.source === id) { if (ids.has(e.target)) return null; seen.add(e.target) }
  return chosen
}

/** What is saved for a group, and the tab once it is linked: link(number) => { nodes, edges }. */
export function grouped(nodes, edges, chosen) {
  const ids = new Map(chosen.map(n => [n.id, newId()])), held = edges.filter(e => ids.has(e.source) && ids.has(e.target))
  const socket = (node, handle) => `${node} ${handle ?? ""}`, at = id => chosen.find(n => n.id === id)
  const inputs = [], outputs = [] // { id, label, sockets: [[node, handle]], cables }
  const add = (list, sockets, label, cables = []) => {
    const of = sockets.map(s => socket(...s)).sort().join("|"), same = list.find(d => d.of === of)
    if (same) return same.cables.push(...cables)
    const taken = list.filter(d => d.base === label).length
    list.push({ id: newId(), of, base: label, label: taken ? `${label} ${taken + 1}` : label, sockets, cables: [...cables] })
  }
  const inputName = (id, handle) => inputsOf(at(id))[handle ?? ""]?.[0] ?? t("Input"), outputName = (id, handle) => outputsOf(at(id).type, at(id).data.value)[handle ?? ""] ?? t("Text")
  for (const cables of Map.groupBy(edges.filter(e => !ids.has(e.source) && ids.has(e.target)), e => socket(e.source, e.sourceHandle)).values())
    // A socket that takes one cable has its own input.
    for (const some of [cables.filter(e => !isSetting(e.targetHandle)), ...cables.filter(e => isSetting(e.targetHandle)).map(e => [e])])
      if (some.length) add(inputs, some.map(e => [e.target, e.targetHandle]), inputName(some[0].target, some[0].targetHandle), [some[0]])
  for (const e of edges.filter(e => ids.has(e.source) && !ids.has(e.target))) add(outputs, [[e.source, e.sourceHandle]], outputName(e.source, e.sourceHandle), [e])
  for (const n of chosen.filter(n => n.type !== "note")) {
    const [main, [, kind] = []] = Object.entries(inputsOf(n))[0] ?? []
    if (main !== undefined && kind === "data-trigger" && !edges.some(e => e.target === n.id)) add(inputs, [[n.id, main]], inputName(n.id, main))
    if (["agent", "action"].includes(n.type) && !edges.some(e => e.source === n.id)) add(outputs, [[n.id, ""]], outputName(n.id, ""))
  }
  const box = chosen.filter(n => n.type !== "note"), left = Math.min(...box.map(n => n.position.x)), top = Math.min(...box.map(n => n.position.y)), right = Math.max(...box.map(n => n.position.x + (n.measured?.width ?? 288)))
  const door = type => (d, i) => ({ id: d.id, type, position: { x: type === "input" ? left - 340 : right + 60, y: top + i * 130 }, data: { value: d.label, params: {} } })
  const content = fromFlow([...chosen.map(n => ({ ...n, id: ids.get(n.id) })), ...inputs.map(door("input")), ...outputs.map(door("output"))], [
    ...held.map(e => ({ ...e, source: ids.get(e.source), target: ids.get(e.target) })),
    ...inputs.flatMap(d => d.sockets.map(([node, handle]) => ({ source: d.id, target: ids.get(node), targetHandle: handle }))),
    ...outputs.flatMap(d => d.sockets.map(([node, handle]) => ({ source: ids.get(node), sourceHandle: handle, target: d.id })))])
  return { content, link: number => {
    const id = newId(), middle = { x: Math.round((left + right) / 2 - 144), y: top }
    return { nodes: [...nodes.filter(n => !ids.has(n.id)).map(n => ({ ...n, selected: false })), { id, type: "linked", position: middle, selected: true, data: { value: String(number), params: {}, wait: true, off: false, collapsed: false } }],
      edges: [...edges.filter(e => !ids.has(e.source) && !ids.has(e.target)), ...inputs.flatMap(d => d.cables.map(e => link({ ...e, target: id, targetHandle: d.id }))), ...outputs.flatMap(d => d.cables.map(e => link({ ...e, source: id, sourceHandle: d.id })))] }
  } }
}
