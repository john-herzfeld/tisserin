import { useSyncExternalStore } from "react"
import { t } from "./settings.js"

// With a finger or on a small screen: the graph is browsed, and a node is set in a sheet, at normal size.
const query = globalThis.matchMedia?.("(pointer: coarse), (max-width: 640px)")
const watch = changed => { query?.addEventListener("change", changed); return () => query?.removeEventListener("change", changed) }
export const isTouch = () => query?.matches ?? false
export const useTouch = () => useSyncExternalStore(watch, isTouch)

/** A sheet at the bottom of the screen. */
export function Sheet({ title, color, close, tools, children }) {
  return (
    <section className="sheet" role="dialog" aria-label={title} style={{ "--family": color }}>
      <header><h2 className="flex-1 truncate">{title}</h2>{tools}<button className="btn btn-ghost btn-circle" aria-label={t("Close")} onClick={close}>✕</button></header>
      <div className="sheet-body">{children}</div>
    </section>
  )
}
