import { useContext } from "react"
import { TextInput } from "./fields.jsx"
import { actionOf, inputsOf, isSetting, pairsOf, SET } from "./graph.js"
import { Editor } from "./nodes.jsx"
import { t } from "./settings.js"

/** user_login -> User login */
export const fieldName = name => name === "text" ? t("Text") : name.replaceAll("_", " ").replace(/^./, c => c.toUpperCase())

const COMPARE = [["is", t("is")], ["is-not", t("is not")], ["contains", t("contains")], ["contains-not", t("does not contain")],
  ["greater", t("is greater than")], ["less", t("is less than")]]
const EMPTY = [["empty", t("is empty")], ["empty-not", t("is not empty")]]
const KINDS = [["number", t("is a number")], ["digits", t("is only digits")], ["letters", t("is only letters")], ["alphanumeric", t("is only letters and digits")], ["ascii", t("is only ASCII")], ["json", t("is a JSON object or list")]]
export const CONDITIONS = [...COMPARE, ...EMPTY, ...KINDS]
/** Tests the data, or a field of what started the workflow. */
export function IfField({ id, data: { value, params } }) {
  const { known, setData, setValue } = useContext(Editor)
  const { field = "", ...others } = params
  const names = [...new Set([...known.map(f => f.name), ...field ? [field] : []])]
  return <>
    {names.length > 0 && <select className="select select-sm w-full nodrag" aria-label={t("Field")} value={field}
      onChange={event => setData(id, { params: event.target.value ? { ...others, field: event.target.value } : others })}>
      <option value="">{t("Data")}</option>
      {names.map(name => <option key={name} value={name}>{fieldName(name)}</option>)}
    </select>}
    <select className="select select-sm w-full nodrag" aria-label={t("Condition")} value={value} onChange={event => setValue(id, event.target.value)}>
      {[[t("Compare"), COMPARE], [t("Type"), KINDS], [t("Empty"), EMPTY]].map(([title, options]) => <optgroup key={title} label={title}>
        {options.map(([key, text]) => <option key={key} value={key}>{text}</option>)}</optgroup>)}
    </select>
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

const LIMITS = ["", "10", "20", "50", "100", "500", "1000"]
export const limitOf = n => n ? t("{n} items at most", { n }) : t("No limit")
/** An agent runs once per item: beyond the limit, if there is one, nothing starts. */
export function EachField({ id, value }) {
  const { setValue } = useContext(Editor)
  return <Choice label={t("Limit")} options={[...new Set([value, ...LIMITS])].sort((a, b) => a - b).map(n => [n, limitOf(n)])} value={value} onChange={next => setValue(id, next)} />
}

export const DELAYS = [["items", t("Wait for every item")], ["trigger", t("Wait for a trigger")], ...[["15", "15 min"], ["60", "1 h"], ["360", "6 h"], ["1440", "24 h"]].map(([key, time]) => [key, t("Wait {time}", { time })])]
export const formatOf = ({ value, params }) => params.format ?? (value === "items" ? "json" : "text")
export function CollectField({ id, data }) {
  const { setData } = useContext(Editor)
  const { value } = data
  return <>
    <Choice label={t("Wait for")} options={DELAYS.some(([key]) => key === value) ? DELAYS : [...DELAYS, [value, t("Wait {time}", { time: `${value} min` })]]} value={value} onChange={next => setData(id, { value: next, params: {} })} />
    <Choice label={t("Format")} options={[["json", t("As a JSON list")], ["text", t("As a text")]]} value={formatOf(data)} onChange={format => setData(id, { params: { format } })} />
  </>
}

const Choice = ({ label, options, value, onChange }) => <select className="select select-sm w-full nodrag" aria-label={label} value={value} onChange={event => onChange(event.target.value)}>
  {options.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
</select>

export const OPERATIONS = {
  keyvalue: [["get", t("Get")], ["set", t("Set")], ["remove", t("Remove")]],
  math: [["add", t("Add")], ["subtract", t("Subtract")], ["multiply", t("Multiply")], ["divide", t("Divide")], ["round", t("Round")], ["min", t("Minimum")], ["max", t("Maximum")]],
}
export function OperationField({ id, type, value }) {
  const { setValue } = useContext(Editor)
  return <Choice label={t("Operation")} options={OPERATIONS[type]} value={value} onChange={next => setValue(id, next)} />
}

const TEXTS = {
  split: [t("Keep"), [["first", t("Keep the first piece")], ["last", t("Keep the last piece")], ["number", t("Keep piece number…")], ["all", t("Keep all, as a JSON list")]]],
  strip: [t("Side"), [["both", t("Both sides")], ["start", t("At the start")], ["end", t("At the end")]]],
  length: [t("Unit"), [["characters", t("Characters")], ["words", t("Words")], ["lines", t("Lines")]]],
}
export function TextField({ id, type, value }) {
  const { setValue } = useContext(Editor)
  if (type in TEXTS) return <Choice label={TEXTS[type][0]} options={TEXTS[type][1]} value={value} onChange={next => setValue(id, next)} />
  return type !== "replace" && <label className="label text-xs whitespace-normal nodrag">
    <input type="checkbox" className="checkbox checkbox-xs" checked={value === "case"} onChange={event => setValue(id, event.target.checked ? "case" : "")} />
    {t("Case sensitive")}
  </label>
}
const HINTS = { separator: t("\\n for a line break"), characters: t("Spaces and line breaks"), with: t("Nothing: removes it") }

/** A key, a value or a field typed in its socket, as long as no cable brings it. */
export function SocketField({ id, name, label, params, action }) {
  const { inputs, setData } = useContext(Editor)
  if (!isSetting(name) || inputs.has(`${id}@${name}`)) return null
  const key = name.startsWith(SET) ? name.slice(SET.length) : name
  const field = key !== name && actionOf(action)?.form.find(f => f.name === key)
  const { [key]: text = "", ...others } = params
  return <TextInput className="input input-sm flex-1 min-w-0 nodrag" aria-label={label} placeholder={field ? field.firstLine ? t("First line of the text") : field.default ?? "" : HINTS[name] ?? label} value={text}
    onChange={next => setData(id, { params: next ? { ...others, [key]: next } : others })} />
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
    {Object.entries(inputsOf({ type, data })).filter(([name]) => name).map(([name, [label]]) => <div key={name} className="flex items-center gap-1">
      {(name in HINTS || name.startsWith(SET)) && <span className="w-24 shrink-0">{label}</span>}<SocketField id={id} name={name} label={label} params={data.params} action={data.value} />{type === "tojson" && <RemovePair id={id} name={name} data={data} />}</div>)}
    {type === "tojson" && <AddPair id={id} value={data.value} />}
  </>
}

/** The settings of an action: the {{names}} its command or address uses. Left empty, a setting takes the field of the same name. */
export function ActionSettings({ id, name, params }) {
  const { actions, known, setData } = useContext(Editor)
  const { fields, defaults, form } = actions.find(a => a.name === name) ?? {}
  if (form) return form.filter(f => f.type !== "text").map(f => <ChoiceField key={f.name} field={f} value={params[f.name] ?? f.default ?? ""}
    onChange={value => setData(id, { params: { ...params, [f.name]: value } })} />)
  return fields?.map(field => <label key={field} className="input input-sm w-full nodrag">
    <span className="label">{fieldName(field)}</span>
    <TextInput aria-label={field} placeholder={known.some(f => f.name === field) ? `{{${field}}}` : defaults?.[field] ?? ""}
      value={params[field] ?? ""} onChange={text => {
        const { [field]: _, ...others } = params
        setData(id, { params: text ? { ...others, [field]: text } : others })
      }} />
  </label>)
}

const chosenIn = value => value.split(",").filter(Boolean)
export const shownIn = ({ type, choices, default: usual }, value = usual ?? "") => type === "text" ? value
  : chosenIn(value).map(v => choices.find(([key]) => key === v)?.[1] ?? v).join(", ")

/** A field of an action with its choices. What is no longer a choice stays visible, to be taken away. */
function ChoiceField({ field: { label, type, choices, default: usual }, value, onChange }) {
  const chosen = type === "checkboxes" ? chosenIn(value) : [value]
  const options = [...choices, ...chosen.filter(v => v && !choices.some(([key]) => key === v)).map(v => [v, `${v} (${t("Removed")})`])]
  if (type === "choice") return <label className="select select-sm w-full nodrag"><span className="label">{label}</span>
    <select aria-label={label} value={value} onChange={event => onChange(event.target.value)}>
      {(!value || usual === "") && <option value="">—</option>}
      {options.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
    </select></label>
  return <div className="choices nodrag" role="group" aria-label={label}><span className="opacity-70">{label}</span>
    {options.map(([key, text]) => <label key={key}><input type="checkbox" className="checkbox checkbox-xs checkbox-primary" checked={chosen.includes(key)}
      onChange={event => onChange(options.map(([k]) => k).filter(k => k === key ? event.target.checked : chosen.includes(k)).join())} />{text}</label>)}</div>
}
