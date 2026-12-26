import { useState } from "react"
import { createPortal } from "react-dom"
import { addKey, change, fromJson, keysOf, kindOf, read, removeKey, renameKey, turnInto, unmarked } from "./schema.js"
import { t } from "./settings.js"

const KINDS = [["text", t("Text")], ["number", t("Number")], ["datetime", t("Datetime")], ["boolean", t("Yes / No")], ["choice", t("Choice")], ["list", t("List")], ["group", t("Group")]]

/** What is typed stays as it is until one leaves the field, even when it is not taken. */
function Typed({ value, commit, ...rest }) {
  const [draft, setDraft] = useState(null)
  return <input {...rest} value={draft ?? value} onChange={event => { setDraft(event.target.value); commit(event.target.value) }} onBlur={() => setDraft(null)} />
}

const KEPT = Object.fromEntries(["onPointerDown", "onPointerMove", "onMouseDown", "onClick", "onDoubleClick", "onContextMenu", "onWheel"].map(name => [name, event => event.stopPropagation()]))
/** A window over the page: the graph under it hears nothing. */
export const Modal = ({ label, close, className = "max-w-4xl", children }) => createPortal(
  <div className="modal modal-open" role="dialog" aria-label={label} {...KEPT} onKeyDown={event => { event.stopPropagation(); if (event.key === "Escape") close() }}>
    <div className={`modal-box flex flex-col gap-3 ${className}`}>{children}</div>
    <div className="modal-backdrop" onClick={close} />
  </div>, document.body)

/** The keys an answer must have, one on each line. */
export function SchemaTable({ value, change: changed }) {
  const [opened, setOpened] = useState([]) // the places, such as "5.0", of the lines that show what is inside them
  const [fresh, setFresh] = useState(null) // the place of the key just added: its name is to be typed
  const [pasted, setPasted] = useState(null)
  const schema = read(value)
  const save = next => changed(JSON.stringify(next))
  const edit = (path, how) => save(change(schema, path, how))
  const open = place => setOpened(all => all.includes(place) ? all : [...all, place])
  const add = (path, place, of) => { edit(path, addKey); if (place) open(place); setFresh([...place ? [place] : [], keysOf(of).length].join(".")) }

  const lines = (parent, path, above) => keysOf(parent).map(([name, of], i) => {
    const here = [...path, name], place = [...above ? [above] : [], i].join("."), kind = kindOf(of), isOpen = opened.includes(place)
    const names = keysOf(parent).map(([key]) => key), inside = keysOf(of), holds = kind === "list" || kind === "group"
    const describe = { "aria-label": t("Description"), value: of.description ?? "", commit: text => edit(here, ({ description, ...rest }) => text ? { ...rest, description: text } : rest) }
    return [<div key={place} className="schema-line" style={{ "--depth": path.length }}>
      {holds || kind === "choice" ? <button className="node-button" aria-label={isOpen ? t("Collapse") : t("Expand")} aria-expanded={isOpen}
        onClick={() => setOpened(isOpen ? opened.filter(p => p !== place) : [...opened, place])}>{isOpen ? "▾" : "▸"}</button> : <span />}
      <Typed aria-label={t("Key")} className="font-semibold" value={name} autoFocus={fresh === place} onFocus={event => fresh === place && event.target.select()} spellCheck="false"
        commit={text => text.trim() && !names.includes(text.trim()) && save(change(schema, path, renameKey(name, text.trim())))} />
      <select aria-label={t("Type")} value={kind} onChange={event => { edit(here, turnInto(event.target.value)); if (["list", "group"].includes(event.target.value)) open(place) }}>
        {kind === "other" && <option value="other">{t("Other")}</option>}{KINDS.map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select>
      {kind === "choice" ? <Typed aria-label={t("Choices")} placeholder={t("one, two, three")} value={of.enum.join(", ")}
        commit={text => edit(here, old => ({ ...old, enum: [...new Set(text.split(",").map(v => v.trim()).filter(Boolean))] }))} />
        : <Typed {...describe} placeholder={inside.length ? t("{n} keys", { n: inside.length }) : t("Description")} />}
      <button className="node-button" aria-label={t("Remove {name}", { name })} title={t("Remove")}
        onClick={() => { setOpened(opened.filter(p => !p.startsWith(above ? `${above}.` : "") || p.split(".").length <= path.length)); save(change(schema, path, removeKey(name))) }}>×</button>
    </div>,
    ...isOpen && kind === "choice" ? [<div key={`${place} description`} className="schema-line is-inside" style={{ "--depth": path.length + 1 }}><span /><Typed {...describe} className="schema-wide" placeholder={t("Description")} /></div>] : [],
    ...isOpen && holds ? [...lines(of, here, place), <div key={`${place} add`} className="schema-line is-inside" style={{ "--depth": path.length + 1 }}><span />
      <button className="schema-add" onClick={() => add(here, place, of)}>+ {t("Key")}</button></div>] : []]
  })

  const take = () => {
    try {
      save(fromJson(pasted.text))
      setOpened([])
      setPasted(null)
    } catch (error) {
      setPasted({ ...pasted, error: error.message })
    }
  }
  return <div className="schema-table nodrag">
    {!schema ? <p className="text-error">{t("This is not the schema of an object.")}</p> : lines(schema, [], "")}
    <div className="flex gap-1 pt-1">
      {schema && <button className="btn btn-xs btn-ghost" onClick={() => add([], "", schema)}>+ {t("Key")}</button>}
      <button className="btn btn-xs btn-ghost" onClick={() => setPasted({ text: !schema ? value : keysOf(schema).length ? JSON.stringify(unmarked(schema).schema, null, 2) : "" })}>{t("Paste JSON")}</button>
    </div>
    {pasted && <Modal label={t("Paste JSON")} close={() => setPasted(null)}>
      <h2 className="font-semibold">{t("A JSON Schema, or an example of the answer")}</h2>
      <textarea autoFocus aria-label="JSON" className="textarea w-full h-[60vh] font-mono" spellCheck="false" value={pasted.text} onChange={event => setPasted({ text: event.target.value })} />
      {pasted.error && <p className="text-error">{pasted.error}</p>}
      <div className="flex justify-end gap-2"><button className="btn btn-sm" onClick={() => setPasted(null)}>{t("Cancel")}</button>
        <button className="btn btn-primary btn-sm" onClick={take}>{t("Done")}</button></div>
    </Modal>}
  </div>
}
