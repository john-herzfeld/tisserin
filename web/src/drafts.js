// What is not saved yet stays in the browser: a page that closes or stops loses nothing.
import { fromFlow, toFlow } from "./graph.js"

const PREFIX = "tisserin-draft:"
const idOf = text => /^\d+$/.test(text) ? Number(text) : text

/** { id: { name, version, graph, layout } } */
export function drafts() {
  const found = new Map()
  for (const key of Object.keys(localStorage)) if (key.startsWith(PREFIX)) {
    try { found.set(idOf(key.slice(PREFIX.length)), JSON.parse(localStorage.getItem(key))) } catch { /* not readable: as if there were none */ }
  }
  return found
}
export function keepDraft({ id, name, version, nodes, edges }) {
  try { localStorage.setItem(PREFIX + id, JSON.stringify({ name, version, ...fromFlow(nodes, edges) })) } catch { /* the browser is full: editing goes on */ }
}
export const dropDraft = id => localStorage.removeItem(PREFIX + id)
/** The tab with its draft. Its version stays the one it was made from: saving over a newer one is refused, as always. */
export const withDraft = (tab, draft) => ({ ...tab, name: draft.name, version: draft.version, ...toFlow(draft) })
