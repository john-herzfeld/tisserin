import { useContext, useEffect, useState } from "react"
import { api } from "./api.js"
import { LongText } from "./fields.jsx"
import { Icon } from "./icons.jsx"
import { Editor } from "./nodes.jsx"
import { Search } from "./pick.jsx"
import { keysOf, marked, read, unmarked } from "./schema.js"
import { t } from "./settings.js"
import { Modal, SchemaTable } from "./table.jsx"

const NONE = "", SHARE = "+" // no name looks like these
const NAME = "[A-Za-z0-9][A-Za-z0-9_\\-]{0,59}"

// What the two kinds say: a schema is a table, a prompt a text.
const WORDS = {
  schema: { title: t("Schema"), chosen: t("Shared schema"), share: t("Share this schema…"), name: t("Name of the schema") },
  prompt: { title: "Prompt", chosen: t("Shared prompt"), share: t("Share this prompt…"), name: t("Name of the prompt") },
}

/** The schema or the prompt of a node: its own, or one that several workflows share. */
export function SharedField({ id, kind, data: { value, params } }) {
  const { shared: all, setData, setValue, saveShared } = useContext(Editor)
  const [mode, setMode] = useState("") // "", list, name or edit
  const [failure, setFailure] = useState("")
  const list = all[kind], words = WORDS[kind], name = params[kind], shared = list.find(s => s.name === name)
  const pick = next => {
    setMode(next === SHARE ? "name" : "")
    if (next !== SHARE) setData(id, next === NONE ? { params: {} } : { value: list.find(s => s.name === next).content, params: { [kind]: next } })
  }
  const share = async event => {
    event.preventDefault()
    const typed = event.target.elements.namedItem("name").value.trim()
    try {
      await saveShared(kind, typed, { content: value, version: 0 })
      setData(id, { params: { [kind]: typed } })
      setMode("")
    } catch (error) {
      setFailure(error.message)
    }
  }
  if (mode === "list") return <Search label={words.title} cancel={() => setMode("")} pick={pick} choices={[{ value: NONE, title: t("Not shared") },
    ...list.map(s => ({ value: s.name, title: s.name })), ...name ? [] : [{ value: SHARE, title: words.share, className: "is-apart" }]]} />
  return <>
    {mode === "name" ? <form className="flex gap-1 nodrag" onSubmit={share} onKeyDown={event => event.key === "Escape" && setMode("")}>
      <input autoFocus required name="name" pattern={NAME} title={t("Letters, digits, - and _")} className="input input-sm flex-1 min-w-0" aria-label={words.name} placeholder={t("Name")} spellCheck="false" onChange={() => setFailure("")} />
      <button type="button" className="btn btn-sm btn-ghost" onClick={() => { setMode(""); setFailure("") }}>{t("Cancel")}</button><button className="btn btn-sm btn-primary">{t("Share")}</button>
    </form> : <div className="flex gap-1">
      <button className="select select-sm flex-1 min-w-0 nodrag" aria-label={words.chosen} aria-expanded="false" onClick={() => setMode("list")}>{name && <Icon name="link" className="size-3.5 shrink-0" />}<span className="truncate">{name ?? t("Not shared")}</span></button>
      {name && <button className="btn btn-sm btn-ghost nodrag" disabled={!shared} onClick={() => setMode("edit")}>{t("Edit")}</button>}
    </div>}
    {failure && mode === "name" && <p className="text-error text-sm">{failure}</p>}
    {kind === "prompt" ? <LongText key={name ?? ""} id={id} aria-label={words.title} title={words.title} value={value} readOnly={!!name} onChange={text => setValue(id, text)} />
      : name ? <p className="px-1 text-sm opacity-70 break-words">{keysOf(read(value) ?? {}).map(([key]) => key).join(", ")}</p>
      : <SchemaTable value={value} change={text => setValue(id, text)} />}
    {mode === "edit" && shared && <EditShared kind={kind} item={shared} save={saveShared} close={() => setMode("")} />}
  </>
}

/** The window where something shared is edited. */
export const EditShared = ({ kind, item, save, close }) => kind === "prompt" ? <SharedPrompt prompt={item} save={(...args) => save(kind, ...args)} close={close} />
  : <SharedSchema schema={item} save={(...args) => save(kind, ...args)} close={close} />

function SharedPrompt({ prompt: { name, content, version, workflows = [] }, save, close }) {
  const [draft, setDraft] = useState(content)
  const [failure, setFailure] = useState("")
  const [busy, setBusy] = useState(false)
  const done = async () => {
    setBusy(true)
    try {
      await save(name, { content: draft, version })
      close()
    } catch (error) {
      setFailure(error.message)
      setBusy(false)
    }
  }
  return <Modal label={name} close={close} className="max-w-4xl">
    <h2 className="font-semibold">{name}</h2>
    <textarea autoFocus className="textarea w-full h-[60vh] text-base" aria-label="Prompt" value={draft} onChange={event => setDraft(event.target.value)} />
    {failure && <p role="alert" className="text-error text-sm">{failure}</p>}
    <div className="flex items-center gap-1">
      <span className="flex items-center gap-1.5 px-2 text-sm" title={[t("Workflows that use it"), ...workflows].join("\n")}><Icon name="workflow" />{workflows.length}</span>
      <span className="flex-1" />
      <button className="btn btn-sm" onClick={close}>{t("Cancel")}</button>
      <button className="btn btn-primary btn-sm" disabled={busy || !draft.trim()} onClick={done}>{t("Save")}</button>
    </div>
  </Modal>
}

/** Edits a schema for all the workflows that use it, and shows what this does to them. */
function SharedSchema({ schema: { name, content, version }, save, close }) {
  const [draft, setDraft] = useState(() => JSON.stringify(marked(read(content))))
  const [effects, setEffects] = useState([])
  const [shown, setShown] = useState("")
  const [failure, setFailure] = useState("")
  const [busy, setBusy] = useState(false)
  const { schema, renamed } = unmarked(read(draft)), body = { content: JSON.stringify(schema), version, renamed }, asked = JSON.stringify(body)
  useEffect(() => {
    let current = true
    const timer = setTimeout(() => api(`schemas/${name}/check`, "POST", body).then(
      found => { if (current) { setEffects(found); setFailure("") } }, error => current && setFailure(error.message)), 250)
    return () => { current = false; clearTimeout(timer) }
  }, [asked])
  const done = async () => {
    setBusy(true)
    try {
      await save(name, body)
      close()
    } catch (error) {
      setFailure(error.message)
      setBusy(false)
    }
  }
  const signs = [["workflow", t("Workflows that use it"), "", effects.map(w => w.name)],
    ["pen", t("Keys renamed in"), "text-warning", effects.filter(w => w.renamed.length).map(w => `${w.name} (${w.renamed.join(", ")})`)],
    ["warning", t("Keys missing in"), "text-error", effects.filter(w => w.broken.length).map(w => `${w.name} (${w.broken.join(", ")})`)]]
  const [, title, color, names] = signs.find(([icon]) => icon === shown) ?? []
  return <Modal label={name} close={close} className="max-w-2xl">
    <h2 className="font-semibold">{name}</h2>
    <SchemaTable value={draft} change={setDraft} />
    {names?.length > 0 && <p className={`text-sm ${color}`}>{title}: {names.join(", ")}</p>}
    {failure && <p role="alert" className="text-error text-sm">{failure}</p>}
    <div className="flex items-center gap-1">
      {signs.map(([icon, label, tint, found]) => (icon === "workflow" || found.length > 0) && <button key={icon} className={`btn btn-sm btn-ghost gap-1.5 px-2 ${tint}`} aria-label={`${label}: ${found.length}`}
        title={[label, ...found].join("\n")} aria-expanded={shown === icon} onClick={() => setShown(shown === icon ? "" : icon)}><Icon name={icon} />{found.length}</button>)}
      <span className="flex-1" />
      <button className="btn btn-sm" onClick={close}>{t("Cancel")}</button>
      <button className="btn btn-primary btn-sm" disabled={busy} onClick={done}>{t("Save")}</button>
    </div>
  </Modal>
}
