// What the pages of the settings are made of.
import { useState } from "react"
import { Icon } from "./icons.jsx"
import { t } from "./settings.js"
import { Sheet, useTouch } from "./touch.jsx"

export const Head = ({ title, note, children }) => <>
  <div className="flex items-center justify-between gap-2"><h1 className="card-title">{title}</h1>{children}</div>
  {note && <p className="text-sm opacity-70">{note}</p>}</>
export const Field = ({ label, className = "flex gap-2", children }) => <><span className="config-label">{label}</span><div className={`min-w-0 ${className}`}>{children}</div></>
export const Text = ({ label, value, change, ...rest }) => <input className="input input-sm w-full" aria-label={label} spellCheck="false" autoComplete="off" value={value} onChange={event => change(event.target.value)} {...rest} />

/** A secret: what is saved is never shown again. value: null as long as it stays. */
export function Secret({ label, value, change, saved, hint }) {
  return saved && value === null ? <>
    <input className="input input-sm w-full" aria-label={label} disabled value={`••••••••  ${t("saved")}`} />
    <button type="button" className="btn btn-sm" onClick={() => change("")}>{t("Replace")}</button></>
    : <Text label={label} type="password" autoComplete="new-password" placeholder={hint} value={value ?? ""} change={change} />
}

/** The button of a line; with a finger, the whole line is the button. */
export const Open = ({ name, children = t("Edit"), ...rest }) => {
  const touch = useTouch()
  return <button className={touch ? "config-open" : "btn btn-xs"} aria-label={t("Edit {name}", { name })} {...rest}>{touch ? <Icon name="next" /> : children}</button>
}

/** What one edits: tried, saved or removed. test, save, remove: what they do. */
export function Box({ title, test, save, remove, used = [], close, keep, locked, children }) {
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
  const form = <form className="config-box" onChange={() => state && !state.busy && setState(null)} onSubmit={event => { event.preventDefault(); go(save, keep ? () => {} : close) }}>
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
