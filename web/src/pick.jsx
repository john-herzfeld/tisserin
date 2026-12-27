import { Fragment, useContext, useState } from "react"
import { choicesFor, kindOf, kindsOf } from "./graph.js"
import { Editor } from "./nodes.jsx"
import { Icon, iconOf } from "./icons.jsx"
import { settings, t } from "./settings.js"
import { isTouch } from "./touch.jsx"
import { copyAddress } from "./transfer.js"

const plain = text => text.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase()
const Count = ({ count }) => count > 0 && <span className="badge badge-xs badge-error" title={t("Firing")}>{count}</span>

/** A search, and what it finds. choices: [{ value, title, detail, hint, note, count }]; grouped: detail is a title above them; all: the choice of all that a text finds, or nothing. */
export function Search({ label, choices, pick, cancel, empty, grouped, all }) {
  const [query, setQuery] = useState("")
  const [at, setAt] = useState(0)
  const words = plain(query).split(/\s+/).filter(Boolean)
  const every = query.trim() && all?.(query.trim())
  const found = [...every ? [every] : [], ...choices.filter(c => words.every(word => plain(`${c.title} ${c.detail ?? ""}`).includes(word)))]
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
      {found.map((choice, i) => <Fragment key={choice.value}>{grouped && choice.detail !== found[i - 1]?.detail && <li role="presentation" className="search-group">{choice.detail}</li>}<li role="option" aria-selected={i === at} title={choice.hint} className={choice.className}
        ref={element => { if (i === at && at) element?.scrollIntoView?.({ block: "nearest" }) }}
        onMouseEnter={() => setAt(i)} onClick={() => pick(choice.value)}>
        {choice.icon && <Icon name={choice.icon} className="size-3.5 shrink-0 opacity-70" />}<span className="flex-1">{choice.title}</span>{choice.note && <span className="opacity-70 whitespace-nowrap">{choice.note}</span>}<Count count={choice.count} /></li></Fragment>)}
      {!found.length && <li className="opacity-70">{choices.length ? t("No result") : empty}</li>}
    </ul>
  </>
}

/** What a Trigger, a Source or an Actionable is: a list, then a line that opens it again. */
export function KindField({ id, type, value, role }) {
  const editor = useContext(Editor)
  const [open, setOpen] = useState(false)
  const [copied, setCopied] = useState(false)
  const kinds = kindsOf(role, editor).filter(k => role !== "trigger" || !editor.inGroup).map(k => ({ ...k, icon: iconOf(k.type, k.start) }))
  const chosen = kinds.find(k => k.value === kindOf(type, value))
  if (type === role || open) return <Search grouped label={t("Choose")} choices={kinds} cancel={() => setOpen(false)} empty={t("None configured")} pick={next => {
    const kind = kinds.find(k => k.value === next)
    if (kind !== chosen) editor.become(id, kind.type, kind.start)
    setOpen(false)
  }} />
  return <div className="flex items-center gap-1">
    <button className="select select-sm flex-1 min-w-0 nodrag" aria-label={t("Choose")} title={chosen?.hint || undefined} aria-expanded="false" onClick={() => setOpen(true)}>
      <span className="truncate">{chosen ? [t("Your apps"), t("Sent by your apps")].includes(chosen.detail) ? chosen.title : `${chosen.detail} · ${chosen.title}` : ["signal", "agent", "action", "dbread", "dbwrite"].includes(type) ? `${value} (${t("Removed")})` : t("No longer configured")}</span></button>
    {type === "signal" && chosen && <button className="btn btn-xs btn-ghost nodrag" onBlur={() => setCopied(false)}
      onClick={async () => setCopied(await copyAddress(`${settings.address}/api/signals/${value}`))}>{copied ? t("Copied") : t("Address")}</button>}
  </div>
}

const LABELS = { alert: t("Search for an alert"), event: t("Search for an event") }

/** The alert or the event a node waits for. */
export function Picker({ id, type, value }) {
  const editor = useContext(Editor)
  const [searching, setSearching] = useState(false)
  const choices = choicesFor(type, editor.monitoring)
  const chosen = choices.find(c => c.value === value)
  if (!value || searching) return <Search label={LABELS[type]} choices={choices} cancel={() => setSearching(false)}
    empty={type === "alert" ? editor.monitoring.error || t("Loading…") : editor.monitoring.eventsError || t("No event")}
    pick={next => { editor.setValue(id, next); setSearching(false) }} />
  const { rules, error, eventsError } = editor.monitoring
  const problem = type === "alert" ? !rules.length && (error || t("Loading…")) : !chosen && eventsError
  return <div className="flex items-center gap-2 text-sm" title={chosen?.hint}>
    {type === "alert" && <span className={`status ${chosen?.count ? "status-error" : "status-success"}`} />}
    <span className="flex-1 opacity-70">{problem ? problem : !chosen ? t("Removed")
      : type === "alert" ? chosen.count ? t("{count} firing", { count: chosen.count }) : "OK" : chosen.note ? t("Next: {time}", { time: chosen.note }) : t("Past")}</span>
    <button className="btn btn-xs btn-ghost nodrag" onClick={() => setSearching(true)}>{t("Change")}</button>
  </div>
}
