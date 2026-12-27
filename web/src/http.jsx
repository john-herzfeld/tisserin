import { useContext } from "react"
import { LongText, TextInput } from "./fields.jsx"
import { headersOf, HOLE, holesOf, METHODS } from "./graph.js"
import { Editor, Socket } from "./nodes.jsx"
import { t } from "./settings.js"

const Choice = ({ label, value, change, options }) => <label className="select select-sm w-full nodrag"><span className="label">{label}</span>
  <select aria-label={label} value={value} onChange={event => change(event.target.value)}>{options.map(([key, text]) => <option key={key} value={key}>{text}</option>)}</select></label>

/** What is chosen in a request. */
export function HttpField({ id, data: { value, params } }) {
  const { setData } = useContext(Editor)
  const { wait, ...others } = params
  return <>
    <Choice label={t("Method")} value={value} change={method => setData(id, { value: method })} options={METHODS.map(method => [method, method])} />
    <Choice label={t("Answer")} value={wait ?? ""} change={next => setData(id, { params: next ? { ...others, wait: next } : others })} options={[["", t("Right away")], ["callback", t("Later, by callback")]]} />
  </>
}

const HINTS = { url: "https://…", read: t("Everything") }

/** What is typed, or brought by a cable: each field has its socket. Row: what holds one, a socket or a line of the sheet. */
export function HttpSockets({ id, data: { value, params }, entries, fields, Row = Socket }) {
  const { inputs, known, setData } = useContext(Editor)
  const linked = name => inputs.has(`${id}@${name}`), numbers = headersOf(params)
  const set = (name, text) => {
    const { [name]: _, ...others } = params
    setData(id, { params: text || name.startsWith("header") ? { ...params, [name]: text } : others })
  }
  const without = n => { const { ["header" + n]: _, ["value" + n]: __, ...others } = params; return others }
  const typed = (name, label, hint) => !linked(name) && <TextInput className="input input-sm flex-1 min-w-0 nodrag" aria-label={label} placeholder={hint} value={params[name] ?? ""} onChange={text => set(name, text)} />
  const shown = holesOf({ value, params }, linked)
  const last = numbers.length ? "value" + numbers.at(-1) : "url"
  const add = fields && numbers.length < 10 && <div className="px-3.5 py-0.5"><button className="btn btn-xs nodrag" onClick={() => set(`header${Math.max(0, ...numbers) + 1}`, "")}>+ {t("Header")}</button></div>
  return Object.entries(entries).filter(([name]) => !name.startsWith(HOLE) || linked(name) || shown.includes(name.slice(HOLE.length))).map(([name, [label, kind]]) => {
    const n = numbers.find(number => name === "value" + number), row = { type: "target", name, kind }
    const hint = HINTS[name] ?? (known.some(f => HOLE + f.name === name) ? t("From the start") : "")
    return <div key={name}>
      {n && fields ? <Row {...row}>
        <TextInput className="input input-sm w-28 shrink-0 nodrag" aria-label={t("Header")} placeholder={t("Header")} value={params["header" + n]} onChange={text => set("header" + n, text)} />
        {typed(name, t("Value of {name}", { name: label }), t("Value")) || <span className="flex-1" />}
        <button className="btn btn-xs btn-ghost nodrag" aria-label={t("Remove this header")} onClick={() => setData(id, { params: without(n) })}>✕</button>
      </Row> : <Row {...row} label={label}>{fields && name && name !== "body" && typed(name, label, hint)}</Row>}
      {fields && name === "body" && !linked(name) && <div className="px-3"><LongText value={params.body ?? ""} onChange={text => set("body", text)} title={t("Body")} aria-label={t("Body")} className="font-mono is-short" spellCheck="false" /></div>}
      {name === last && add}
    </div>
  })
}
