import { useContext, useState } from "react"
import { createPortal } from "react-dom"
import { when } from "./api.js"
import { useApi } from "./grafana.jsx"
import { Editor } from "./nodes.jsx"
import { t } from "./settings.js"

/** JSON on several lines, its values as they are written: parsed, long numbers would change. Any other text as it is. */
export function pretty(text) {
  try {
    if (typeof JSON.parse(text) !== "object") return text
  } catch {
    return text
  }
  let depth = 0
  const line = () => `\n${"  ".repeat(depth)}`
  return text.match(/"(?:\\.|[^"\\])*"|\{\s*\}|\[\s*\]|[{}[\],:]|[^\s{}[\],:"]+/g).map(part => {
    if (part === "{" || part === "[") { depth++; return part + line() }
    if (part === "}" || part === "]") { depth--; return line() + part }
    return part === "," ? part + line() : part === ":" ? ": " : part.length > 1 && /^[{[]/.test(part) ? part[0] + part.at(-1) : part
  }).join("")
}

/** What went through in the last run that could come here. */
export function PreviewField({ id }) {
  const run = useContext(Editor).lastFor(id)
  const [large, setLarge] = useState(false)
  const step = run?.steps.findLast(s => s.node_id === id)
  const found = useApi(run && step ? `runs/${run.id}/steps/${encodeURIComponent(step.key)}` : "")
  if (!run) return <p className="text-xs opacity-70">{t("Not run yet")}</p>
  const text = found?.output === undefined ? "" : pretty(found.output)
  const stopped = !step && run.status === "failed" && run.steps.find(s => s.status === "failed" && s.error)?.error // why nothing came here
  const shown = stopped || (!step ? run.status === "running" ? t("Waiting") : t("Nothing came here in the last run") : !found ? t("Loading…") : found.error || text || t("Empty"))
  const keep = Object.fromEntries(["onPointerDown", "onMouseDown", "onClick", "onDoubleClick", "onContextMenu", "onWheel"].map(name => [name, event => event.stopPropagation()]))
  return <>
    <pre className={`query-result nodrag nowheel ${stopped || found?.error ? "text-error" : ""}`} aria-label={t("Preview")}>{shown.slice(0, 5000)}</pre>
    <div className="flex items-center text-xs"><span className="flex-1 opacity-70">{when(run.created_at)}</span>
      {text && <button className="btn btn-xs btn-ghost nodrag" onClick={() => setLarge(true)}>{t("Enlarge")}</button>}</div>
    {large && createPortal(
      <div className="modal modal-open" role="dialog" aria-label={t("Preview")} {...keep} onKeyDown={event => { event.stopPropagation(); if (event.key === "Escape") setLarge(false) }}>
        <div className="modal-box max-w-4xl flex flex-col gap-3">
          <h2 className="font-semibold">{t("Preview")}</h2>
          <pre className="step-text">{text}</pre>
          <button autoFocus className="btn btn-primary btn-sm self-end" onClick={() => setLarge(false)}>{t("Close")}</button>
        </div>
        <div className="modal-backdrop" onClick={() => setLarge(false)} />
      </div>, document.body)}
  </>
}
