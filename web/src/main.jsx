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
    if (settings.sso && !problem) return location.replace("/api/login/start")
    return root.render(<Login problem={problem} />)
  }
  if (location.hash || location.search) history.replaceState(null, "", "/")
  const found = await answer.json()
  if (!answer.ok) return root.render(<div role="alert" className="alert alert-error">{found.detail.message}</div>)
  Object.assign(settings, found)
  const { App } = await import("./app.jsx")
  root.render(<App />)
}

function Login({ problem = "" }) {
  const [token, setToken] = useState("")
  const [error, setError] = useState(problem)
  const submit = async event => {
    event.preventDefault()
    const answer = await fetch("/api/login", { method: "POST", body: JSON.stringify({ token }), headers: { "content-type": "application/json" } })
    if (answer.ok) return start()
    setError((await answer.json().catch(() => null))?.detail?.message ?? t("Error {status}.", { status: answer.status }))
  }
  return (
    <form onSubmit={submit} className="card bg-base-100 shadow-sm max-w-sm mx-auto mt-16"><div className="card-body">
      <span role="img" aria-label="Tisserin" className="brand brand-full" />
      {settings.token && <input type="password" autoFocus autoComplete="current-password" className="input w-full" aria-label={t("Token")} placeholder={t("Token")}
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
