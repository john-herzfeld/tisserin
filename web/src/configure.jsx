import { useCallback, useEffect, useState } from "react"
import { api, when } from "./api.js"
import { Uses } from "./home.jsx"
import { Icon } from "./icons.jsx"
import { settings, t } from "./settings.js"
import { EditShared } from "./shared.jsx"
import { chooseTheme, theme } from "./theme.js"
import { isTouch, Sheet, useTouch } from "./touch.jsx"

const TOOLS = { // title, button to add one, what it is
  agents: [t("Agents"), null, t("Deprecated: use an HTTP node, saved in a group, or an action. The agents already declared still work.")],
  actions: [t("Actions"), t("Add an action"), t("What the workflows can do in your other tools.")],
  signals: [t("Signals"), t("Add a signal"), t("What your tools announce, and what starts a workflow.")],
  calendars: [t("Calendars"), t("Add a calendar"), t("Their events start workflows.")],
  databases: [t("Databases"), t("Add a database"), t("What the workflows read, write and watch.")] }
const DATABASES = { postgresql: "PostgreSQL", mysql: "MySQL", mariadb: "MariaDB" }
const SERVICES = { // title, what it brings, { setting: [label, what is used when it is empty] }
  grafana: ["Grafana", t("Alerts"), { GRAFANA_URL: [t("Address"), "https://grafana.example.com"], GRAFANA_FOLDER: [t("Folder"), t("All")], GRAFANA_GROUP_BY: [t("Group by label"), t("Folder")] }],
  loki: ["Loki", "Logs", { LOKI_URL: [t("Address"), "http://loki:3100"], LOKI_TENANT: [t("Tenant"), ""], LOKI_LABEL: [t("Label of the sources"), "container"] }],
  prometheus: ["Prometheus", t("Metrics"), { PROMETHEUS_URL: [t("Address"), "http://prometheus:9090"] }],
  kafka: ["Kafka", t("Messages"), { KAFKA_BOOTSTRAP: [t("Address"), "kafka:9092"], KAFKA_PREFIX: [t("Prefix of the topics"), "tisserin."], KAFKA_SIGNALS: [t("Prefix of the signals"), "tisserin.signals."] }],
  email: ["Email", "SMTP", { SMTP_HOST: [t("Server"), "smtp.example.com"], SMTP_PORT: ["Port", "587"], SMTP_USERNAME: [t("User"), ""], SMTP_FROM: [t("From"), "Tisserin <tisserin@example.com>"], SMTP_ALLOWED: [t("Allowed recipients"), t("All")] }] }
const GENERAL = { TISSERIN_TIMEZONE: t("Time zone"), TISSERIN_DATA_LANG: t("Language of the texts written"), TISSERIN_TIMEOUT_MINUTES: t("Longest answer (minutes)"),
  TISSERIN_KEEP_DAYS: t("Runs kept (days)"), TISSERIN_WORKERS: t("Steps at once, for each worker"), TISSERIN_CALENDARS_SECONDS: t("Calendars read every (seconds)"), TISSERIN_NAMES: t("Names shown") }
const ICONS = { general: "settings", agents: "agent", actions: "action", signals: "signal", calendars: "calendar", databases: "database", schemas: "schema", prompts: "prompt", connections: "service", history: "history", deployment: "server" }
const NAMED = Object.fromEntries(Object.values(SERVICES).flatMap(([title, , fields]) => Object.entries(fields).map(([key, [label]]) => [key, `${title}: ${label}`])))
const what = name => GENERAL[name] ?? NAMED[name] ?? ({ SMTP_PASSWORD: `Email: ${t("Password")}` }[name] ?? name.replace(/^(\w)(\w+)_TOKEN$/, (_, a, b) => `${a}${b.toLowerCase()}: Token`))

const Head = ({ title, note, children }) => <>
  <div className="flex items-center justify-between gap-2"><h1 className="card-title">{title}</h1>{children}</div>
  {note && <p className="text-sm opacity-70">{note}</p>}</>
const Field = ({ label, className = "flex gap-2", children }) => <><span className="config-label">{label}</span><div className={`min-w-0 ${className}`}>{children}</div></>
const Text = ({ label, value, change, ...rest }) => <input className="input input-sm w-full" aria-label={label} spellCheck="false" autoComplete="off" value={value} onChange={event => change(event.target.value)} {...rest} />

/** A secret: what is saved is never shown again. value: null as long as it stays. */
function Secret({ label, value, change, saved }) {
  return saved && value === null ? <>
    <input className="input input-sm w-full" aria-label={label} disabled value={`••••••••  ${t("saved")}`} />
    <button type="button" className="btn btn-sm" onClick={() => change("")}>{t("Replace")}</button></>
    : <Text label={label} type="password" autoComplete="new-password" value={value ?? ""} change={change} />
}

/** The button of a line; with a finger, the whole line is the button. */
const Open = ({ name, children = t("Edit"), ...rest }) => {
  const touch = useTouch()
  return <button className={touch ? "config-open" : "btn btn-xs"} aria-label={t("Edit {name}", { name })} {...rest}>{touch ? <Icon name="next" /> : children}</button>
}

/** What one edits: tried, saved or removed. test, save, remove: what they do. */
function Box({ title, test, save, remove, used = [], close, locked, children }) {
  const touch = useTouch()
  const [state, setState] = useState(null) // { busy }, { fine } or { error }
  const go = async (action, after) => {
    setState({ busy: true })
    try {
      await action()
      after ? after() : setState({ fine: true })
    } catch (error) {
      setState({ error: error.message })
    }
  }
  const form = <form className="config-box" onChange={() => state && !state.busy && setState(null)} onSubmit={event => { event.preventDefault(); go(save, close) }}>
    <div className="config-fields">{children}</div>
    {state?.error && <p role="alert" className="text-error text-sm break-words">{state.error}</p>}
    <div className="config-actions flex flex-wrap items-center justify-end gap-2">
      {remove && <button type="button" className="btn btn-sm btn-ghost text-error" disabled={state?.busy || used.length > 0 || locked} title={used.length ? [t("Workflows that use it"), ...used].join("\n") : undefined}
        onClick={() => confirm(t("Remove?")) && go(remove, close)}>{t("Remove")}</button>}
      <span className="flex-1" />
      {state?.busy && <span className="loading loading-spinner loading-sm" />}
      {state?.fine && <span role="status" className="text-sm"><i className="config-dot is-fine" />{t("Answers")}</span>}
      {close && !touch && <button type="button" className="btn btn-sm btn-ghost" onClick={close}>{t("Cancel")}</button>}
      {test && <button type="button" className="btn btn-sm" disabled={state?.busy} onClick={() => go(test)}>{t("Test")}</button>}
      <button className="btn btn-primary btn-sm" disabled={state?.busy || locked}>{t("Save")}</button>
    </div>
  </form>
  return touch && close ? <><div className="config-veil" /><Sheet title={title} close={close}>{form}</Sheet></> : form
}

const slugOf = (name, kind) => name.toLowerCase().normalize("NFD").replace(/[^a-z0-9.]+/g, kind === "actions" || kind === "signals" ? "." : "-").replace(/^[-.]+|[-.]+$/g, "")
  .split(".").filter(Boolean).reduce((a, part, i) => i === 0 ? part : i === 1 ? `${a}.${part}` : `${a}-${part}`, "")

function ToolBox({ kind, item, kafka, locked, done, close }) {
  const [form, setForm] = useState(() => ({ name: item?.name ?? "", slug: item?.slug ?? null, by: item?.by === "kafka" ? "kafka" : "http", url: item?.url ?? "", topic: item?.topic ?? "", fields: item?.fields ?? "",
    type: item?.type ?? "postgresql", address: item?.address ?? "", database: item?.database ?? "", user: item?.user ?? "", password: item ? null : "", write: item?.write ?? false,
    headers: (item?.headers ?? []).map(name => ({ name, value: null, saved: true })) }))
  const set = change => setForm(old => ({ ...old, ...change }))
  const slug = form.slug ?? slugOf(form.name, kind), path = `settings/${kind}/${encodeURIComponent(slug || "-")}`
  const body = kind === "databases" ? { name: form.name, type: form.type, address: form.address, database: form.database, user: form.user, password: form.password, write: form.write, new: !item } : { name: form.name, by: form.by, url: form.url, topic: form.topic, fields: form.fields, new: !item, headers: form.headers.filter(h => h.name || h.value).map(({ name, value }) => ({ name, value })) }
  const header = (i, change) => set({ headers: form.headers.map((h, j) => j === i ? { ...h, ...change } : h) })
  return <Box title={item?.name ?? TOOLS[kind][1]} locked={locked} used={item?.used} close={close} test={kind === "signals" ? null : () => api(`${path}/test`, "POST", body)}
    save={async () => { await api(path, "PUT", body); await done() }} remove={item && (async () => { await api(path, "DELETE"); await done() })}>
    <Field label={t("Name")}><Text label={t("Name")} autoFocus={!isTouch()} required maxLength="80" value={form.name} change={name => set({ name })} /></Field>
    {!item && <Field label={t("Identifier")}><Text label={t("Identifier")} required className="input input-sm w-full font-mono" value={slug} change={slug => set({ slug })} /></Field>}
    {kind === "signals" ? <Field label={t("Fields")}><Text label={t("Fields")} placeholder="number=issue.number, title=issue.title" value={form.fields} change={fields => set({ fields })} /></Field> : kind === "databases" ? <>
      <Field label={t("Type")}><select className="select select-sm w-full" aria-label={t("Type")} value={form.type} onChange={event => set({ type: event.target.value })}>{Object.entries(DATABASES).map(([key, name]) => <option key={key} value={key}>{name}</option>)}</select></Field>
      <Field label={t("Address")}><Text label={t("Address")} required placeholder={`db.example.com:${form.type === "postgresql" ? 5432 : 3306}`} value={form.address} change={address => set({ address })} /></Field>
      <Field label={t("Database")}><Text label={t("Database")} required value={form.database} change={database => set({ database })} /></Field>
      <Field label={t("User")}><Text label={t("User")} value={form.user} change={user => set({ user })} /></Field>
      <Field label={t("Password")}><Secret label={t("Password")} saved={item?.hasPassword} value={form.password} change={password => set({ password })} /></Field>
      <Field label={t("Writing")}><label className="flex items-center gap-2 text-sm"><input type="checkbox" className="toggle toggle-sm" checked={form.write} onChange={event => set({ write: event.target.checked })} />{t("Allowed")}</label></Field>
    </> : <>
      {kind !== "calendars" && (kafka || form.by === "kafka") && <Field label={t("Called by")}><select className="select select-sm w-full" aria-label={t("Called by")} value={form.by} onChange={event => set({ by: event.target.value })}>
        <option value="http">{t("Address")}</option><option value="kafka">{t("Kafka topic")}</option></select></Field>}
      {form.by === "kafka" ? <>
        <Field label={t("Topic")}><Text label={t("Topic")} required value={form.topic} change={topic => set({ topic })} /></Field>
        <Field label={t("Message")}><Text label={t("Message")} placeholder="prompt={{text}}, id={{id}}" value={form.fields} change={fields => set({ fields })} /></Field>
      </> : <>
        <Field label={t("Address")}><Text label={t("Address")} required placeholder="https://" value={form.url} change={url => set({ url })} /></Field>
        {form.headers.map((h, i) => <Field key={i} label={i ? "" : t("Headers")} className="config-header">
          <Text label={t("Header")} className="input input-sm w-full" placeholder="Authorization" value={h.name} readOnly={h.saved && h.value === null} change={name => header(i, { name })} />
          <Secret label={t("Value")} saved={h.saved} value={h.value} change={value => header(i, { value })} />
          <button type="button" className="btn btn-sm btn-ghost btn-square" aria-label={t("Remove the header")} onClick={() => set({ headers: form.headers.filter((_, j) => j !== i) })}><Icon name="close" /></button></Field>)}
        <Field label=""><button type="button" className="btn btn-xs btn-ghost" onClick={() => set({ headers: [...form.headers, { name: "", value: "" }] })}>+ {t("Header")}</button></Field>
      </>}
    </>}
  </Box>
}

const HOW = { http: t("Address"), kafka: t("Kafka topic"), command: t("Command"), plugin: t("Plug-in"), "built-in": t("Built in"), signal: t("Fields") }

function Tools({ kind, found, reload }) {
  const [opened, setOpened] = useState(null) // the slug, or "" for a new one
  const [title, add, note] = TOOLS[kind], items = found[kind], shared = { kind, kafka: !!found.services.kafka.values.KAFKA_BOOTSTRAP, locked: !found.editable, done: reload, close: () => setOpened(null) }
  return <>
    <Head title={title} note={note}>{add && <button className="btn btn-primary btn-sm" disabled={!found.editable} onClick={() => setOpened("")}>{add}</button>}</Head>
    {opened === "" && <ToolBox {...shared} />}
    {items.length > 0 && <div className="overflow-x-auto"><table className="table table-sm config-table">
      <thead><tr><th>{t("Name")}</th><th className="w-full">{kind === "signals" ? t("Fields") : t("How it is called")}</th><th>{t("Used by")}</th><th></th></tr></thead>
      <tbody>{items.map(item => {
        const fixed = !["http", "kafka", "signal", "database"].includes(item.by), isOpen = opened === item.slug, detail = item.by === "database" ? `${item.address}/${item.database}` : item.url ?? item.topic ?? item.command ?? (item.by === "signal" ? item.fields : "")
        return [<tr key={item.slug}><td className="c-name font-semibold whitespace-nowrap">{item.name}</td>
          <td className="c-more max-w-0"><div className="truncate" title={detail}>{item.by !== "signal" && (DATABASES[item.type] ?? HOW[item.by])}{detail && item.by !== "signal" && " · "}<code>{detail}</code></div></td>
          <td className="c-side"><Uses names={item.used} /></td>
          <td className="c-act text-right whitespace-nowrap">{fixed ? item.by !== "built-in" && <span className="config-fixed text-xs opacity-70">{t("Set at deployment")}</span>
            : <Open name={item.name} aria-expanded={isOpen} onClick={() => setOpened(isOpen ? null : item.slug)} />}</td></tr>,
        isOpen && <tr key={`${item.slug} box`} className="is-box"><td colSpan="4"><ToolBox {...shared} item={item} /></td></tr>]
      })}</tbody></table></div>}
  </>
}

function ServiceBox({ name, service, locked, done, close }) {
  const [, , fields] = SERVICES[name], label = name === "email" ? t("Password") : "Token"
  const [form, setForm] = useState(service.values)
  const [secret, setSecret] = useState(null)
  const changes = { ...Object.fromEntries(Object.entries(form).filter(([key, value]) => value !== service.values[key])), ...service.secret && secret !== null && { [service.secret]: secret } }
  return <Box title={SERVICES[name][0]} locked={locked} close={close} test={() => api(`settings/services/${name}/test`, "POST", changes)} save={async () => { await api("settings", "PUT", changes); await done() }}>
    {Object.entries(fields).map(([key, [title, empty]]) => <Field key={key} label={title}><Text label={title} placeholder={empty} value={form[key]} change={value => setForm({ ...form, [key]: value })} /></Field>)}
    {service.secret && <Field label={label}><Secret label={label} saved={service.hasSecret} value={secret} change={setSecret} /></Field>}
  </Box>
}

function Connections({ found, reload }) {
  const [opened, setOpened] = useState(null)
  const [states, setStates] = useState({}) // { service: "" when it answers, or the problem }
  useEffect(() => {
    let current = true
    setStates({})
    for (const [name, { values }] of Object.entries(found.services)) if (Object.values(values)[0])
      api(`settings/services/${name}/test`, "POST", {}).then(() => "", error => error.message).then(state => current && setStates(old => ({ ...old, [name]: state })))
    return () => { current = false }
  }, [found])
  return <>
    <Head title={t("Connections")} note={t("Passwords are encrypted, and never shown again.")} />
    <div className="overflow-x-auto"><table className="table table-sm config-table">
      <thead><tr><th>{t("Name")}</th><th>{t("Type")}</th><th className="w-full">{t("Address")}</th><th>{t("Status")}</th><th></th></tr></thead>
      <tbody>{Object.entries(SERVICES).map(([name, [title, type]]) => {
        const service = found.services[name], [address] = Object.values(service.values), state = states[name], isOpen = opened === name
        return [<tr key={name}><td className="c-name font-semibold">{title}</td><td className="c-none">{type}</td><td className="c-more max-w-0"><div className="truncate" title={address}><code>{address}</code></div></td>
          <td className="c-side whitespace-nowrap" title={state}><i className={`config-dot ${!address || state === undefined ? "" : state ? "is-wrong" : "is-fine"}`} />{!address ? t("Not set") : state === undefined ? "…" : state ? t("Error") : t("Connected")}</td>
          <td className="c-act text-right whitespace-nowrap"><Open name={title} aria-expanded={isOpen} onClick={() => setOpened(isOpen ? null : name)}>{address ? t("Edit") : t("Set up")}</Open></td></tr>,
        isOpen && <tr key={`${name} box`} className="is-box"><td colSpan="5"><ServiceBox name={name} service={service} locked={!found.editable} done={reload} close={() => setOpened(null)} /></td></tr>]
      })}</tbody></table></div>
  </>
}

function General({ found, reload }) {
  const [form, setForm] = useState(found.general)
  const [saved, setSaved] = useState(false)
  const [look, setLook] = useState(theme)
  const set = (key, value) => { setForm({ ...form, [key]: value }); setSaved(false) }
  return <>
    <Head title={t("General")} />
    <div className="config-box"><div className="config-fields"><Field label={t("Theme")}>
      <select className="select select-sm w-full" aria-label={t("Theme")} title={t("For this browser")} value={look} onChange={event => { chooseTheme(event.target.value); setLook(event.target.value) }}>
        <option value="">{t("Same as the system")}</option><option value="light">{t("Light")}</option><option value="dark">{t("Dark")}</option></select></Field></div></div>
    <Box locked={!found.editable} save={async () => {
      await api("settings", "PUT", Object.fromEntries(Object.entries(form).filter(([key, value]) => value !== found.general[key])))
      await reload()
      setSaved(true)
    }}>
      {Object.keys(form).map(key => <Field key={key} label={GENERAL[key]}>{key === "TISSERIN_DATA_LANG"
        ? <select className="select select-sm w-full" aria-label={GENERAL[key]} value={form[key]} onChange={event => set(key, event.target.value)}>{found.languages.map(lang => <option key={lang} value={lang}>{new Intl.DisplayNames(settings.lang, { type: "language" }).of(lang)}</option>)}</select>
        : key === "TISSERIN_TIMEZONE" ? <><Text label={GENERAL[key]} required list="zones" value={form[key]} change={value => set(key, value)} /><datalist id="zones">{Intl.supportedValuesOf("timeZone").map(zone => <option key={zone} value={zone} />)}</datalist></>
          : key === "TISSERIN_NAMES" ? <Text label={GENERAL[key]} placeholder="slug=Name, slug=Name" value={form[key]} change={value => set(key, value)} />
          : <Text label={GENERAL[key]} type="number" min="1" required value={form[key]} change={value => set(key, value)} />}</Field>)}
    </Box>
    {saved && <p role="status" className="text-sm"><i className="config-dot is-fine" />{t("Saved")}</p>}
  </>
}

/** kind: "schemas" or "prompts". */
function Registry({ kind: part, shared, saveShared, loadShared }) {
  const kind = part.slice(0, -1), list = shared[kind]
  const [opened, setOpened] = useState(null)
  const [failure, setFailure] = useState("")
  const remove = name => confirm(t("Delete “{name}”?", { name })) && api(`${part}/${name}`, "DELETE").then(loadShared).then(() => setFailure(""), error => setFailure(error.message))
  const item = list.find(s => s.name === opened)
  return <>
    <Head title={kind === "prompt" ? t("Prompts") : t("Schemas")} note={t("Those that workflows share. A node shares its own.")} />
    {failure && <p role="alert" className="text-error text-sm">{failure}</p>}
    {!list.length ? <p>{t("None")}</p> : <table className="table table-sm config-table"><thead><tr><th className="w-full">{t("Name")}</th><th>{t("Used by")}</th><th></th></tr></thead>
      <tbody>{list.map(({ name, workflows }) => <tr key={name}><td className="c-name font-semibold">{name}</td><td className="c-side"><Uses names={workflows} /></td>
        <td className="c-act text-right whitespace-nowrap"><button className="btn btn-xs btn-ghost btn-square" disabled={workflows.length > 0} aria-label={t("Remove {name}", { name })} onClick={() => remove(name)}><Icon name="trash" /></button>{" "}
          <Open name={name} onClick={() => setOpened(name)} /></td></tr>)}</tbody></table>}
    {item && <EditShared kind={kind} item={item} save={saveShared} close={() => setOpened(null)} />}
  </>
}

function History({ shared, saveShared, reload, locked }) {
  const touch = useTouch()
  const [changes, setChanges] = useState(null)
  const [old, setOld] = useState(null) // a schema or a prompt as it was, to be saved again: { kind, item }
  const [failure, setFailure] = useState("")
  const load = useCallback(() => api("changes").then(setChanges, error => setFailure(error.message)), [])
  useEffect(() => { load() }, [load])
  const restore = async ({ id, kind, name }) => {
    try {
      setFailure("")
      if (shared[kind]) return setOld({ kind, item: { ...shared[kind].find(s => s.name === name) ?? { version: 0 }, ...await api(`changes/${id}/content`) } })
      if (!confirm(t("Restore?"))) return
      await api(`changes/${id}/restore`, "POST")
      await reload()
      await load()
    } catch (error) {
      setFailure(error.message)
    }
  }
  return <>
    <Head title={t("History")} />
    {failure && <p role="alert" className="text-error text-sm">{failure}</p>}
    {!changes ? !failure && <p>{t("Loading…")}</p> : !changes.length ? <p>{t("None")}</p> : <div className="overflow-x-auto"><table className="table table-sm config-table">
      <thead><tr><th>{t("Date")}</th><th className="w-full">{t("Change")}</th><th>{t("By")}</th><th></th></tr></thead>
      <tbody>{changes.map(change => <tr key={change.id}><td className="c-more whitespace-nowrap">{when(change.created_at)}{touch && change.author && ` · ${change.author}`}</td>
        <td className="c-name"><span className="opacity-70">{t(change.about)} · </span>{what(change.name)}{change.removed && <span className="badge badge-sm badge-ghost ml-2">{t("Removed")}</span>}</td>
        <td className="c-none whitespace-nowrap">{change.author || "—"}</td>
        <td className="c-act text-right">{!change.current && !change.removed && <button className="btn btn-xs" disabled={locked && !shared[change.kind]} onClick={() => restore(change)}>{t("Restore")}</button>}</td></tr>)}</tbody></table></div>}
    {old && <EditShared {...old} save={async (...args) => { await saveShared(...args); await load() }} close={() => setOld(null)} />}
  </>
}

function Deployment({ found: { deployment: d } }) {
  const lines = [["Version", d.version], [t("Address"), d.address], [t("Sign-in"), [d.accounts, d.token && "Token"].filter(Boolean).join(", ") || t("This computer only")], [t("Accounts"), d.users.join(", ")],
    [t("Token of the tools"), d.webhookToken ? t("Set") : t("Not set")], [t("Plug-ins"), d.plugins.join(", ")], [t("Topics of the answers"), d.answers.join(", ")]]
  return <>
    <Head title={t("Deployment")} note={t("Changed where Tisserin is installed.")} />
    <dl className="config-fields config-list text-sm">{lines.map(([label, value]) => <div key={label} className="contents"><dt className="config-label">{label}</dt><dd className="break-words min-w-0">{value || "—"}</dd></div>)}</dl>
  </>
}

/** The settings: a list on the left, one part on the right. */
export function Configure({ shared, saveShared, loadShared, changed }) {
  const touch = useTouch()
  const [chosen, setPart] = useState(null)
  const part = chosen ?? (touch ? null : "general") // with a finger: the list first, then one part
  const [found, setFound] = useState(null)
  const [failure, setFailure] = useState("")
  const load = useCallback(() => api("settings").then(setFound, error => setFailure(error.message)), [])
  useEffect(() => { load() }, [load])
  const reload = useCallback(async () => { await Promise.all([load(), changed()]) }, [load, changed])
  if (!found) return failure ? <div role="alert" className="alert alert-error">{failure}</div> : <p>{t("Loading…")}</p>
  const groups = [["", [["general", t("General")]]], [t("Tools"), [...Object.entries(TOOLS).filter(([kind]) => kind !== "agents" || found.agents.length).map(([kind, [title]]) => [kind, title, found[kind].length]), ["schemas", t("Schemas"), shared.schema.length], ["prompts", t("Prompts"), shared.prompt.length]]],
    [t("Services"), [["connections", t("Connections"), Object.values(found.services).filter(s => Object.values(s.values)[0]).length]]],
    ["Tisserin", [["history", t("History")], ["deployment", t("Deployment")]]]]
  const own = { schemas: Registry, prompts: Registry, connections: Connections, general: General, history: History, deployment: Deployment }
  const Part = own[part] ?? Tools
  return <div className="config">
    {(!touch || !part) && <nav className="config-nav" aria-label={t("Settings")}>{groups.map(([title, items]) => <div key={title}>{title && <h2>{title}</h2>}
      {items.map(([key, label, count]) => <button key={key} aria-current={part === key ? "page" : undefined} onClick={() => setPart(key)}><Icon name={ICONS[key]} className="size-4 shrink-0" /><b>{label}</b><span>{count}{touch && <Icon name="next" />}</span></button>)}</div>)}</nav>}
    {touch && part && <button className="btn btn-ghost btn-sm justify-self-start -mx-2" onClick={() => setPart(null)}><Icon name="back" />{t("Settings")}</button>}
    {part && <div className="card bg-base-100 shadow-sm min-w-0"><div className="card-body">
      {!found.editable && <div role="alert" className="alert">{t("Set TISSERIN_KEY to change the settings here.")}</div>}
      <Part key={part} kind={part} found={found} reload={reload} locked={!found.editable} shared={shared} saveShared={saveShared} loadShared={loadShared} />
    </div></div>}
  </div>
}
