import { BaseEdge, EdgeLabelRenderer, EdgeToolbar, useEdges, useNodesStore } from "@xyflow/react"
import { useContext } from "react"
import { Icon } from "./icons.jsx"
import { Editor } from "./nodes.jsx"
import { number } from "./progress.jsx"
import { draw, labels, routes, unmoved } from "./routes.js"
import { t } from "./settings.js"

let seen = {}, known = { of: "", ways: {}, places: {}, boxes: [] }
/** The way of every cable, found again when something moves. While a node is dragged, only of those it touches: all of them would be too slow. */
function find(state, edges) {
  // Every cable asks: the answer is the same until the nodes or the cables change.
  if (seen.state !== state || seen.edges !== edges) seen = { state, edges, found: look(state.nodeLookup, edges) }
  return seen.found
}
function look(nodeLookup, edges) {
  const boxes = [], sockets = {}
  let dragged = false
  for (const [id, { type, measured, dragging, internals: { positionAbsolute: { x, y }, handleBounds } }] of nodeLookup) {
    if (type === "note" || !measured?.width || !handleBounds) continue
    dragged ||= dragging
    boxes.push({ id, x, y, width: measured.width, height: measured.height })
    for (const h of handleBounds.source ?? []) sockets[`${id}:${h.id ?? ""}`] = [x + h.x + h.width, y + h.y + h.height / 2]
    for (const h of handleBounds.target ?? []) sockets[`${id}@${h.id ?? ""}`] = [x + h.x, y + h.y + h.height / 2]
  }
  const cables = edges.flatMap(e => {
    const from = `${e.source}:${e.sourceHandle ?? ""}`, a = sockets[from], b = sockets[`${e.target}@${e.targetHandle ?? ""}`]
    return a && b ? [{ id: e.id, from, x1: a[0], y1: a[1], x2: b[0], y2: b[1] }] : []
  })
  const of = JSON.stringify([boxes, cables, !!dragged])
  if (known.of !== of) {
    const ways = routes(boxes, cables, dragged ? unmoved(known, boxes, cables) : {})
    known = { of, ways, places: labels(ways, boxes), boxes }
  }
  return known
}

/** A cable; once clicked, a cross removes it. */
function Cable({ id, selected, interactionWidth, ...ends }) {
  const { cut, counts } = useContext(Editor)
  const edges = useEdges()
  // One by one: a cable is only drawn again when its own way changes.
  const found = useNodesStore(state => find(state, edges).ways[id])
  const placeX = useNodesStore(state => find(state, edges).places[id]?.[0]), placeY = useNodesStore(state => find(state, edges).places[id]?.[1])
  const way = found ?? [[ends.sourceX, ends.sourceY], [ends.targetX, ends.targetY]], x = placeX ?? way[0][0], y = placeY ?? way[0][1], count = counts[id]
  return <>
    <BaseEdge id={id} path={draw(way)} interactionWidth={interactionWidth} />
    {count > 1 && !selected && <EdgeLabelRenderer><span className="cable-count" style={{ transform: `translate(-50%, -50%) translate(${x}px, ${y}px)` }}>×{number(count)}</span></EdgeLabelRenderer>}
    <EdgeToolbar edgeId={id} x={x} y={y} isVisible={!!selected} className="nodrag nopan" style={{ pointerEvents: "all", zIndex: 1001 }}>
      <button className="cable-cut" aria-label={t("Delete this cable")} title={t("Delete this cable")} onClick={() => cut(id)}><Icon name="close" /></button>
    </EdgeToolbar>
  </>
}
export const edgeTypes = { default: Cable }

/** The cable that passes under a node, among some: the one nearest to its center. */
export function cableUnder(root, { position: { x, y }, measured }, ids) {
  const width = measured?.width ?? 288, height = measured?.height ?? 150
  let found = null, nearest = Infinity
  for (const edge of root.querySelectorAll(".react-flow__edge")) {
    const path = ids.has(edge.dataset.id) && edge.querySelector(".react-flow__edge-path")
    if (!path) continue
    const length = path.getTotalLength(), steps = Math.max(1, Math.ceil(length / 12))
    for (let i = 0; i <= steps; i++) {
      const point = path.getPointAtLength(length * i / steps)
      const dx = Math.abs(point.x - x - width / 2), dy = Math.abs(point.y - y - height / 2)
      if (dx < width / 2 && dy < height / 2 && dx + dy < nearest) { nearest = dx + dy; found = edge.dataset.id }
    }
  }
  return found
}
