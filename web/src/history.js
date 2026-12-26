import { signature } from "./graph.js"

const MOST = 100
const same = (a, b) => a.nodes === b.nodes && a.edges === b.edges || signature("", a) === signature("", b)

/** What an edit is about. Several in a row about the same thing are a single one: a text being typed, nodes being dragged. */
function subject(before, after) {
  const old = new Map(before.nodes.map(n => [n.id, n]))
  if (after.nodes.some(n => !old.has(n.id))) return "add"
  if (after.nodes.length < before.nodes.length || after.edges.length < before.edges.length) return "remove"
  if (after.edges.length > before.edges.length) return "link"
  const changed = after.nodes.filter(n => old.get(n.id).data !== n.data).map(n => n.id)
  return changed.length ? `set ${changed}` : after.nodes.some(n => old.get(n.id).position !== n.position || old.get(n.id).width !== n.width || old.get(n.id).height !== n.height) ? "move" : "link"
}
const PAUSE = { add: 0, link: 0, remove: 100 } // a node and its cables are removed one after the other
const isDragged = tab => tab.nodes.some(n => n.dragging || n.resizing)

/** The tab after a change, with what is needed to come back. joined: this change ends the one before. */
export function remember(before, after, joined = false, now = Date.now()) {
  if (same(before, after)) return after
  const about = subject(before, after), last = before.last
  const goesOn = joined || last?.about === about && (about === "move" && isDragged(before) || now - last.at < (PAUSE[about] ?? 700))
  const past = before.past ?? []
  return { ...after, future: [], last: { about: joined && last ? last.about : about, at: now },
    past: goesOn && past.length ? past : [...past, { nodes: before.nodes, edges: before.edges }].slice(-MOST) }
}

/** The nodes keep the size they have on the screen: they are not measured again. */
function back(tab, { nodes, edges }, past, future) {
  const sizes = new Map(tab.nodes.map(n => [n.id, n.measured]))
  return { ...tab, past, future, last: null, edges: edges.map(e => ({ ...e, selected: false })),
    nodes: nodes.map(n => ({ ...n, measured: sizes.get(n.id) ?? n.measured, selected: false, dragging: false })) }
}
const now = ({ nodes, edges }) => ({ nodes, edges })
export const canUndo = tab => Boolean(tab.past?.length)
export const canRedo = tab => Boolean(tab.future?.length)
export const undo = tab => canUndo(tab) ? back(tab, tab.past.at(-1), tab.past.slice(0, -1), [...tab.future, now(tab)]) : tab
export const redo = tab => canRedo(tab) ? back(tab, tab.future.at(-1), [...tab.past, now(tab)], tab.future.slice(0, -1)) : tab
