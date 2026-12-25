import { useContext, useState } from "react"
import { choicesFor } from "./graph.js"
import { Editor } from "./nodes.jsx"
import { settings, t } from "./settings.js"
import { isTouch } from "./touch.jsx"
import { copyAddress } from "./transfer.js"

const plain = text => text.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase()
const Count = ({ count }) => count > 0 && <span className="badge badge-xs badge-error" title={t("Firing")}>{count}</span>

/** A search, and what it finds. choices: [{ value, title, detail, hint, note, count }]. */
export function Search({ label, choices, pick, cancel, empty }) {
  const [query, setQuery] = useState("")
  const [at, setAt] = useState(0)
  const words = plain(query).split(/\s+/).filter(Boolean)
  const found = choices.filter(c => words.every(word => plain(`${c.title} ${c.detail ?? ""}`).includes(word)))
  return <>
    <input className="input input-sm w-full nodrag" autoFocus={!isTouch()} role="combobox" aria-expanded="true" aria-label={label} placeholder={t("Search…")}
      value={query} onChange={event => { setQuery(event.target.value); setAt(0) }} onKeyDown={event => {
        if (event.key === "Enter" && found[at]) pick(found[at].value)
        if (event.key === "Escape") cancel?.()
        const step = { ArrowDown: 1, ArrowUp: -1 }[event.key]
        if (!step) return
        event.preventDefault()
        setAt(Math.max(0, Math.min(found.length - 1, at + step)))
      }} />
    <ul className="search-results nodrag nowheel" role="listbox">
      {found.map((choice, i) => <li key={choice.value} role="option" aria-selected={i === at} title={choice.hint}
        ref={element => { if (i === at && at) element?.scrollIntoView?.({ block: "nearest" }) }}
        onMouseEnter={() => setAt(i)} onClick={() => pick(choice.value)}>
        <span className="flex-1">{choice.title}</span>{choice.note && <span className="opacity-70 whitespace-nowrap">{choice.note}</span>}<Count count={choice.count} /></li>)}
      {!found.length && <li className="opacity-70">{choices.length ? t("No result") : empty}</li>}
    </ul>
  </>
}

const LABELS = { agent: t("Search for an agent"), signal: t("Search for a signal"), action: t("Search for an action"), alert: t("Search for an alert"), event: t("Search for an event") }

/** A node that becomes what is chosen in it: its name goes to the title, and a single line is left here. */
export function Picker({ id, type, value }) {
  const editor = useContext(Editor)
  const [searching, setSearching] = useState(false)
  const [copied, setCopied] = useState(false)
  const chosen = choicesFor(type, value, editor).find(c => c.value === value)
  const isDraft = !value || ["signal", "action"].includes(type) && !value.includes(".")
  if (isDraft || searching) return <Search label={LABELS[type]} choices={choicesFor(type, value, editor)} cancel={() => setSearching(false)}
    empty={type === "alert" ? editor.monitoring.error || t("Loading…") : type === "event" ? editor.monitoring.eventsError || t("No event") : t("None configured")}
    pick={next => { editor.setValue(id, next); setSearching(false) }} />
  const { rules, error, eventsError } = editor.monitoring
  const problem = type === "alert" ? !rules.length && (error || t("Loading…")) : type === "event" && !chosen && eventsError
  return <div className="flex items-center gap-2 text-sm" title={chosen?.hint}>
    {type === "alert" && <span className={`status ${chosen?.count ? "status-error" : "status-success"}`} />}
    <span className="flex-1 opacity-70">{problem ? problem : !chosen ? t("Removed")
      : type === "alert" ? chosen.count ? t("{count} firing", { count: chosen.count }) : "OK" : type === "event" ? chosen.note ? t("Next: {time}", { time: chosen.note }) : t("Past") : chosen.detail ?? t("Agent")}</span>
    {type === "signal" && chosen && <button className="btn btn-xs btn-ghost nodrag" onBlur={() => setCopied(false)}
      onClick={async () => setCopied(await copyAddress(`${settings.address}/api/signals/${value}`))}>{copied ? t("Copied") : t("Address")}</button>}
    <button className="btn btn-xs btn-ghost nodrag" onClick={() => setSearching(true)}>{t("Change")}</button>
  </div>
}
