import { BaseEdge, EdgeToolbar, getSmoothStepPath } from "@xyflow/react"
import { useContext } from "react"
import { Icon } from "./icons.jsx"
import { Editor } from "./nodes.jsx"
import { t } from "./settings.js"

/** A cable; once clicked, a cross removes it. */
function Cable({ id, selected, interactionWidth, ...ends }) {
  const { cut } = useContext(Editor)
  const [path, x, y] = getSmoothStepPath({ ...ends, borderRadius: 6 })
  return <>
    <BaseEdge id={id} path={path} interactionWidth={interactionWidth} />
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
