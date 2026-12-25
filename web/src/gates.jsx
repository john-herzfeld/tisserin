import { useContext } from "react"
import { TextInput } from "./fields.jsx"
import { inputsOf, pairsOf } from "./graph.js"
import { Editor } from "./nodes.jsx"
import { t } from "./settings.js"

/** user_login -> User login */
export const fieldName = name => name === "text" ? t("Text") : name.replaceAll("_", " ").replace(/^./, c => c.toUpperCase())

/** A condition: this field of the start has this value. */
export function FilterField({ id, data }) {
  const { known, setData, setValue } = useContext(Editor)
  const field = data.params.field ?? ""
  const names = [...new Set([...known.map(f => f.name), ...field && field !== "text" ? [field] : []])]
  return <>
    <select className="select select-sm w-full nodrag" aria-label={t("Field")} value={field} onChange={event => setData(id, { params: { field: event.target.value } })}>
      <option value="" disabled>{t("Field")}</option>
      <option value="text">{t("Text")}</option>
      {names.map(name => <option key={name} value={name}>{fieldName(name)}</option>)}
    </select>
    {field && <TextInput className="input input-sm w-full nodrag" aria-label={t("Expected value")} placeholder={field === "text" ? t("Contains") : t("Is")}
      value={data.value} onChange={text => setValue(id, text)} />}
  </>
}

const LEADS = [["", t("At the start")], ...[["15", "15 min"], ["60", "1 h"], ["1440", t("{n} d", { n: 1 })]].map(([key, time]) => [key, t("{time} before", { time })])]
export function LeadField({ id, params }) {
  const { setData } = useContext(Editor)
  const { before = "" } = params
  return (
    <select className="select select-sm w-full nodrag" aria-label={t("When")} value={before} onChange={event => setData(id, { params: event.target.value ? { before: event.target.value } : {} })}>
      {!LEADS.some(([key]) => key === before) && <option value={before}>{t("{time} before", { time: `${before} min` })}</option>}
      {LEADS.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
    </select>
  )
}

const DELAYS = [["15", "15 min"], ["60", "1 h"], ["360", "6 h"], ["1440", "24 h"]]
export function GroupField({ id, value }) {
  const { setValue } = useContext(Editor)
  return (
    <select className="select select-sm w-full nodrag" aria-label={t("Delay")} value={value} onChange={event => setValue(id, event.target.value)}>
      {!DELAYS.some(([key]) => key === value) && <option value={value}>{value} min</option>}
      {DELAYS.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
    </select>
  )
}

export const OPERATIONS = [["get", t("Get")], ["set", t("Set")], ["remove", t("Remove")]]
export function OperationField({ id, value }) {
  const { setValue } = useContext(Editor)
  return <select className="select select-sm w-full nodrag" aria-label={t("Operation")} value={value} onChange={event => setValue(id, event.target.value)}>
    {OPERATIONS.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
  </select>
}

/** A key or a value typed in its socket, as long as no cable brings it. */
export function SocketField({ id, name, params }) {
  const { inputs, setData } = useContext(Editor)
  if (!/^(key|value)/.test(name) || inputs.has(`${id}@${name}`)) return null
  const label = name.startsWith("key") ? t("Key") : t("Value")
  const { [name]: text = "", ...others } = params
  return <TextInput className="input input-sm flex-1 min-w-0 nodrag" aria-label={label} placeholder={label} value={text}
    onChange={next => setData(id, { params: next ? { ...others, [name]: next } : others })} />
}

export function RemovePair({ id, name, data: { value, params } }) {
  const { setData } = useContext(Editor)
  const n = name.replace("key", ""), pairs = pairsOf(value)
  if (!name.startsWith("key") || pairs.length < 2) return null
  const { ["key" + n]: _, ["value" + n]: __, ...others } = params
  return <button className="btn btn-xs btn-ghost nodrag ml-auto" aria-label={t("Remove this key")} onClick={() => setData(id, { value: pairs.filter(p => p !== n).join(), params: others })}>✕</button>
}

export function AddPair({ id, value }) {
  const { setValue } = useContext(Editor)
  const pairs = pairsOf(value)
  // 20 settings at most in a node.
  return pairs.length < 10 && <button className="btn btn-xs nodrag" aria-label={t("Add a key")} onClick={() => setValue(id, [...pairs, Math.max(0, ...pairs) + 1].join())}>+ {t("Key")}</button>
}

/** In the sheet, where there are no sockets. */
export function SocketFields({ id, type, data }) {
  return <>
    {Object.keys(inputsOf({ type, data })).filter(Boolean).map(name => <div key={name} className="flex items-center gap-1">
      <SocketField id={id} name={name} params={data.params} />{type === "tojson" && <RemovePair id={id} name={name} data={data} />}</div>)}
    {type === "tojson" && <AddPair id={id} value={data.value} />}
  </>
}

/** The settings of an action: the {{names}} its command or address uses. Left empty, a setting takes the field of the same name. */
export function ActionSettings({ id, name, params }) {
  const { actions, known, setData } = useContext(Editor)
  const { fields, defaults } = actions.find(a => a.name === name) ?? {}
  return fields?.map(field => <label key={field} className="input input-sm w-full nodrag">
    <span className="label">{fieldName(field)}</span>
    <TextInput aria-label={field} placeholder={known.some(f => f.name === field) ? `{{${field}}}` : defaults?.[field] ?? ""}
      value={params[field] ?? ""} onChange={text => {
        const { [field]: _, ...others } = params
        setData(id, { params: text ? { ...others, [field]: text } : others })
      }} />
  </label>)
}
