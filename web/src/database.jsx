import { useContext } from "react"
import { api } from "./api.js"
import { LongText } from "./fields.jsx"
import { Try, useApi } from "./grafana.jsx"
import { placeholders, SET } from "./graph.js"
import { Editor } from "./nodes.jsx"
import { settings, t } from "./settings.js"

export const baseName = slug => settings.databases.find(d => d.slug === slug)?.name ?? slug

/** A query. Each :name in it is a socket; what was typed for a name that is gone goes with it. */
export function QueryField({ id, type, data: { value, params } }) {
  const { setData, inputs } = useContext(Editor)
  const { sql = "" } = params, names = placeholders(sql)
  const change = next => setData(id, { params: { sql: next, ...Object.fromEntries(placeholders(next).filter(name => name in params && name !== "sql").map(name => [name, params[name]])) } })
  const values = Object.fromEntries(names.filter(name => params[name]).map(name => [name, params[name]]))
  return <>
    <LongText value={sql} onChange={change} aria-label="SQL" title="SQL" className="font-mono is-short" spellCheck="false"
      placeholder={type === "dbread" ? "SELECT * FROM orders WHERE id = :id" : "UPDATE orders SET seen = true WHERE id = :id"} />
    {type === "dbread" && !names.some(name => inputs.has(`${id}@${SET}${name}`)) && <Try key={value} query={sql} ask={() => api(`databases/${value}/try`, "POST", { sql, values })} />}
  </>
}

const EVERY = [["1", "1 min"], ["5", "5 min"], ["15", "15 min"], ["60", "1 h"], ["1440", "24 h"]]
export const every = (minutes = "5") => t("Every {time}", { time: EVERY.find(([key]) => key === minutes)?.[1] ?? `${minutes} min` })

const Choice = ({ label, value, change, children }) => <select className="select select-sm w-full nodrag" aria-label={label} value={value} onChange={event => change(event.target.value)}>{children}</select>

/** The table whose new rows start the workflow. A row is new when its number, or its date, is higher than the last one seen. */
export function RowsField({ id, data: { value, params } }) {
  const { setData } = useContext(Editor)
  const found = useApi(`databases/${value}/tables`), tables = Array.isArray(found) ? found : []
  const { table = "", column = "", minutes = "5" } = params, columns = tables.find(one => one.name === table)?.columns ?? []
  const set = change => setData(id, { params: { ...params, ...change } })
  return <>
    <Choice label={t("Database")} value={value} change={next => setData(id, { value: next, params: minutes === "5" ? {} : { minutes } })}>
      {settings.databases.map(({ slug, name }) => <option key={slug} value={slug}>{name}</option>)}
      {!settings.databases.some(d => d.slug === value) && <option value={value}>{value} ({t("Removed")})</option>}</Choice>
    <Choice label={t("Table")} value={table} change={name => set({ table: name, column: tables.find(one => one.name === name).columns[0] })}>
      {!table && <option value="">{!found ? t("Loading…") : tables.length ? t("Choose a table") : t("No table to watch")}</option>}
      {table && !tables.some(one => one.name === table) && <option value={table}>{table}</option>}
      {tables.map(({ name }) => <option key={name} value={name}>{name}</option>)}</Choice>
    {columns.length > 1 && <Choice label={t("Date")} value={column} change={column => set({ column })}>
      {!columns.includes(column) && <option value={column}>{column}</option>}
      {columns.map(name => <option key={name} value={name}>{name}</option>)}</Choice>}
    <Choice label={t("Interval")} value={minutes} change={next => set({ minutes: next })}>
      {!EVERY.some(([key]) => key === minutes) && <option value={minutes}>{every(minutes)}</option>}
      {EVERY.map(([key]) => <option key={key} value={key}>{every(key)}</option>)}</Choice>
    {found?.error && <p role="alert" className="text-error text-xs break-words">{found.error}</p>}
  </>
}
