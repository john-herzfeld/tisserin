import { useState } from "react"
import { createRoot } from "react-dom/client"
import { settings, t } from "./settings.js"
import { applyTheme } from "./theme.js"

applyTheme()
// /?open=12 shows a workflow, even when one has to sign in first.
const asked = new URLSearchParams(location.search).get("open")
if (/^\d+$/.test(asked ?? "")) sessionStorage.setItem("open", asked)

const root = createRoot(document.getElementById("planner"))

// The editor is loaded once the language and the settings are known.
async function start() {
  const answer = await fetch("/api/config")
  if (answer.status === 401) {
    const problem = { "#refused": t("This account has no access."), "#unreachable": t("The sign-in service does not answer.") }[location.hash]
    if (settings.setup) return root.render(<Welcome />)
    if (settings.sso && !settings.password && !problem) return location.replace("/api/login/start")
    return root.render(<Login problem={problem} />)
  }
  if (location.hash || location.search) history.replaceState(null, "", "/")
  const found = await answer.json()
  if (!answer.ok) return root.render(<div role="alert" className="alert alert-error">{found.detail.message}</div>)
  Object.assign(settings, found)
  const { App } = await import("./app.jsx")
  root.render(<App />)
}

const send = (path, body) => fetch(`/api/${path}`, { method: "POST", body: JSON.stringify(body), headers: { "content-type": "application/json" } })
const problemOf = async answer => (await answer.json().catch(() => null))?.detail?.message ?? t("Error {status}.", { status: answer.status })

/** The first visit of a new installation. */
function Welcome() {
  const [form, setForm] = useState({ password: "", again: "", code: "" })
  const [error, setError] = useState("")
  const field = (name, label, rest) => <input className="input w-full" aria-label={label} placeholder={label} required value={form[name]} onChange={event => setForm({ ...form, [name]: event.target.value })} {...rest} />
  const submit = async event => {
    event.preventDefault()
    if (form.password !== form.again) return setError(t("The two passwords are different."))
    const answer = await send("setup", { code: form.code, password: form.password })
    if (!answer.ok) return setError(await problemOf(answer))
    settings.setup = false
    return start()
  }
  return (
    <form onSubmit={submit} className="card bg-base-100 shadow-sm max-w-sm mx-auto mt-10"><div className="card-body gap-3">
      <span role="img" aria-label="Tisserin" className="brand brand-full" />
      <h1 className="card-title">{t("Welcome")}</h1>
      <p className="text-sm opacity-70">{t("Choose the password of this Tisserin.")}</p>
      {field("password", t("Password"), { type: "password", autoFocus: true, minLength: 10, autoComplete: "new-password" })}
      {field("again", t("Again"), { type: "password", autoComplete: "new-password" })}
      {field("code", t("Setup code"), { placeholder: t("Setup code, shown in the logs"), autoComplete: "off", spellCheck: "false", className: "input w-full font-mono" })}
      <code className="text-xs opacity-70 break-words">docker compose logs web</code>
      {error && <p role="alert" className="text-error">{error}</p>}
      <button className="btn btn-primary">{t("Start")}</button>
    </div></form>
  )
}

function Login({ problem = "" }) {
  const [token, setToken] = useState("")
  const [error, setError] = useState(problem)
  const submit = async event => {
    event.preventDefault()
    const answer = await send("login", { token })
    if (answer.ok) return start()
    setError(await problemOf(answer))
  }
  const label = settings.password ? t("Password") : t("Token")
  return (
    <form onSubmit={submit} className="card bg-base-100 shadow-sm max-w-sm mx-auto mt-16"><div className="card-body">
      <span role="img" aria-label="Tisserin" className="brand brand-full" />
      {settings.token && <input type="password" autoFocus autoComplete="current-password" className="input w-full" aria-label={label} placeholder={label}
        value={token} onChange={event => setToken(event.target.value)} />}
      {error && <p role="alert" className="text-error">{error}</p>}
      {settings.token && <button className="btn btn-primary" disabled={!token}>{t("Sign in")}</button>}
      {settings.sso && <a className="btn" href="/api/login/start">{t("Sign in with your account")}</a>}
    </div></form>
  )
}

fetch("/api/language").then(answer => answer.json()).then(found => {
  Object.assign(settings, found)
  document.documentElement.lang = settings.lang
  return start()
}).catch(() => root.render(<div role="alert" className="alert alert-error">{t("Tisserin does not answer.")}</div>))
