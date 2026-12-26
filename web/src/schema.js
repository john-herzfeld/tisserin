// A JSON Schema seen as a table of keys. The schema stays the only truth: what the table does not show is kept.
import { t } from "./settings.js"

const isObject = found => found !== null && typeof found === "object" && !Array.isArray(found)
const group = (properties = {}) => ({ type: "object", properties, required: Object.keys(properties), additionalProperties: false })
const EMPTY = group()
const WAS = "x-was" // while a shared schema is edited: the name each key had

/** null when the table cannot show it. */
export function read(value) {
  if (!value.trim()) return EMPTY
  try {
    const found = JSON.parse(value)
    return isObject(found) && found.type === "object" ? found : null
  } catch {
    return null
  }
}

export function kindOf(schema) {
  if (Array.isArray(schema?.enum)) return schema.type === "string" && schema.enum.every(v => typeof v === "string") ? "choice" : "other"
  if (schema?.type === "string" && schema.format === "date-time") return "datetime"
  return { string: "text", number: "number", integer: "number", boolean: "boolean", array: "list", object: "group" }[schema?.type] ?? "other"
}

/** What holds the keys of a group, or those of the items of a list. */
const holder = schema => schema.type === "object" ? schema : schema.type === "array" && schema.items?.type === "object" ? schema.items : null
const held = (schema, inner) => schema.type === "object" ? inner : { ...schema, items: inner }
export const keysOf = schema => Object.entries(holder(schema)?.properties ?? {})

/** The schema, with a change made to what is at this path. */
export function change(schema, [name, ...rest], edit) {
  if (name === undefined) return edit(schema)
  const inner = holder(schema)
  return held(schema, { ...inner, properties: { ...inner.properties, [name]: change(inner.properties[name], rest, edit) } })
}

export const turnInto = kind => ({ description, [WAS]: was }) => ({
  ...{ text: { type: "string" }, datetime: { type: "string", format: "date-time" }, number: { type: "number" }, boolean: { type: "boolean" }, choice: { type: "string", enum: [] }, list: { type: "array", items: { type: "string" } }, group: EMPTY }[kind],
  ...description && { description }, ...was && { [WAS]: was } })

/** A list of texts that gets a key becomes a list of objects. */
export function addKey(schema) {
  const inner = holder(schema) ?? EMPTY, properties = inner.properties ?? {}
  let name = "key"
  for (let n = 2; name in properties; n++) name = `key${n}`
  return held(schema, { ...inner, properties: { ...properties, [name]: { type: "string" } }, required: [...inner.required ?? [], name] })
}
export const removeKey = name => schema => {
  const inner = holder(schema), { [name]: _, ...properties } = inner.properties
  if (schema.type === "array" && !Object.keys(properties).length) return { ...schema, items: { type: "string" } }
  return held(schema, { ...inner, properties, ...inner.required && { required: inner.required.filter(k => k !== name) } })
}
export const renameKey = (name, next) => schema => {
  const inner = holder(schema), renamed = key => key === name ? next : key
  return held(schema, { ...inner, properties: Object.fromEntries(Object.entries(inner.properties).map(([key, of]) => [renamed(key), of])), ...inner.required && { required: inner.required.map(renamed) } })
}

const inKeys = (schema, edit) => {
  const inner = holder(schema)
  return inner?.properties ? held(schema, { ...inner, properties: Object.fromEntries(Object.entries(inner.properties).map(([name, of]) => [name, edit(name, of)])) }) : schema
}
export const marked = schema => inKeys(schema, (name, of) => ({ ...marked(of), [WAS]: name }))
/** The schema without the marks, and the keys renamed since: [{ path, name }], the path being the old one. */
export function unmarked(schema) {
  const renamed = []
  const clean = (part, path) => inKeys(part, (name, { [WAS]: was = name, ...of }) => {
    if (was !== name) renamed.push({ path: [...path, was], name })
    return clean(of, [...path, was])
  })
  return { schema: clean(schema, []), renamed }
}

/** The schema of an example. */
function guess(found) {
  if (Array.isArray(found)) return { type: "array", items: found.length ? guess(found[0]) : { type: "string" } }
  if (isObject(found)) return group(Object.fromEntries(Object.entries(found).map(([key, value]) => [key, guess(value)])))
  if (/^\d{4}-\d\d-\d\dT\d\d:\d\d/.test(found)) return { type: "string", format: "date-time" }
  return { type: typeof found === "number" || typeof found === "boolean" ? typeof found : "string" }
}
/** A schema, or an example of what is expected. Throws what is wrong with it. */
export function fromJson(text) {
  let found
  try {
    found = JSON.parse(text)
  } catch {
    throw new Error(t("Invalid JSON."))
  }
  if (!isObject(found)) throw new Error(t("Expected a JSON object."))
  return found.type === "object" && isObject(found.properties) ? found : guess(found)
}
