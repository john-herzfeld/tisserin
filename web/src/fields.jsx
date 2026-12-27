import { useEffect, useRef, useState } from "react"
import { createPortal } from "react-dom"
import { api, when } from "./api.js"
import { ANY } from "./graph.js"
import { buildCron, local, morning, parseCron, STEPS_OF } from "./schedule.js"
import { settings, t } from "./settings.js"

/** The text being typed stays in the field: read back through the graph, it would come late, and the cursor would jump
    to the end. A change made elsewhere is taken. */
export function useDraft(value, commit) {
  const [draft, setDraft] = useState(value)
  const sent = useRef(value)
  useEffect(() => {
    if (value === sent.current) return
    sent.current = value
    setDraft(value)
  }, [value])
  return [draft, next => { sent.current = next; setDraft(next); commit(next) }]
}

export function TextInput({ value, onChange, ...rest }) {
  const [draft, change] = useDraft(value, onChange)
  return <input {...rest} value={draft} onChange={event => change(event.target.value)} />
}

/** A date and its time. The browser shows its own field once it is used: empty, it can say what it takes by default. */
export function MomentInput({ value, placeholder, ...rest }) {
  const [used, setUsed] = useState(false)
  const isMoment = /^\d{4}-\d\d-\d\dT\d\d:\d\d$/.test(value)
  return <TextInput {...rest} value={value} placeholder={placeholder || t("Date and time")} type={isMoment || used && !value ? "datetime-local" : "text"} max="2999-12-31T23:59"
    onFocus={() => setUsed(true)} onBlur={() => setUsed(false)} />
}

/** A long text: the field grows with it, and opens in a window. */
export function LongText({ value, onChange, title, className = "", ...rest }) {
  const [draft, change] = useDraft(value, onChange)
  const [large, setLarge] = useState(false)
  const props = { ...rest, value: draft, onChange: event => change(event.target.value) }
  // Nothing that happens in the window may reach the graph behind.
  const keep = Object.fromEntries(["onPointerDown", "onPointerMove", "onMouseDown", "onClick", "onDoubleClick", "onContextMenu", "onWheel"]
    .map(name => [name, event => event.stopPropagation()]))
  return <>
    <textarea {...props} className={`textarea long-text nodrag nowheel nopan ${className}`} />
    <button className="btn btn-xs btn-ghost nodrag" onClick={() => setLarge(true)}>{t("Enlarge")}</button>
    {large && createPortal(
      <div className="modal modal-open" role="dialog" aria-label={title} {...keep}
        onKeyDown={event => { event.stopPropagation(); if (event.key === "Escape") setLarge(false) }}>
        <div className="modal-box max-w-4xl flex flex-col gap-3">
          <h2 className="font-semibold">{title}</h2>
          <textarea {...props} autoFocus aria-label={t("{title}, enlarged", { title })} className={`textarea w-full h-[60vh] text-base ${className}`} />
          <button className="btn btn-primary btn-sm self-end" onClick={() => setLarge(false)}>{t("Done")}</button>
        </div>
        <div className="modal-backdrop" onClick={() => setLarge(false)} />
      </div>, document.body)}
  </>
}

const two = number => String(number).padStart(2, "0")
const upTo = (count, step = 1) => Array.from({ length: Math.ceil(count / step) }, (_, i) => i * step)

function Pick({ label, value, options, onChange, className = "" }) {
  return <select aria-label={label} className={`select select-sm w-auto nodrag ${className}`} value={value} onChange={event => onChange(+event.target.value)}>
    {options.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
  </select>
}

const minutes = current => [...new Set([...upTo(60, 5), current])].sort((a, b) => a - b).map(m => [m, two(m)])
function Time({ hour, minute, onChange }) {
  return <span className="inline-flex items-center gap-1">
    <Pick label={t("Hour")} value={hour} options={upTo(24).map(h => [h, two(h)])} onChange={hour => onChange({ hour, minute })} />
    <b>:</b>
    <Pick label={t("Minute")} value={minute} options={minutes(minute)} onChange={minute => onChange({ hour, minute })} />
  </span>
}

const MODES = [["days", t("Days")], ["week", t("Week")], ["month", t("Month")],
  ["hours", t("Hours")], ["minutes", t("Minutes")], ["custom", "Cron"]]
export const weekday = (day, style) => new Intl.DateTimeFormat(settings.lang, { weekday: style, timeZone: "UTC" }).format(Date.UTC(2023, 0, 1 + day)) // a Sunday
const WEEK = [1, 2, 3, 4, 5, 6, 0].map(day => [day, weekday(day, "narrow"), weekday(day, "long")])
const DEFAULT_STEP = { minutes: 15, hours: 1, days: 1 }

function Next({ expression }) {
  const [text, setText] = useState("")
  useEffect(() => {
    if (!expression.trim()) return setText("")
    let current = true
    const timer = setTimeout(() => api(`cron?expression=${encodeURIComponent(expression)}`)
      .then(time => t("Next: {time}", { time: when(time) }), error => error.message)
      .then(result => current && setText(result)), 400)
    return () => { current = false; clearTimeout(timer) }
  }, [expression])
  return <p className="text-xs opacity-70">{text}</p>
}

export function CronField({ value, onChange }) {
  const parsed = parseCron(value)
  const [free, setFree] = useState(false) // "Cron" chosen, even when the expression is a usual rhythm
  const plan = free ? { mode: "custom" } : parsed
  const set = change => onChange(buildCron({ ...parsed, ...change }))
  const choose = mode => {
    setFree(mode === "custom")
    if (mode !== "custom") set({ mode, step: DEFAULT_STEP[mode] })
  }
  const steps = unit => <Pick label={t("Interval")} value={plan.step} onChange={step => set({ step })}
    options={STEPS_OF[unit].map(n => [n, `${n} ${unit === "hours" ? "h" : "min"}`])} />
  return <>
    <select aria-label={t("Rhythm")} className="select select-sm w-full nodrag" value={plan.mode} onChange={event => choose(event.target.value)}>
      {MODES.map(([mode, label]) => <option key={mode} value={mode}>{label}</option>)}
    </select>
    {plan.mode === "week" && <div className="join w-full" role="group" aria-label={t("Days")}>{WEEK.map(([day, letter, name]) => {
      const on = plan.days.includes(day)
      return <button key={day} aria-label={name} aria-pressed={on} title={name} className={`btn btn-xs join-item flex-1 nodrag ${on ? "btn-primary" : ""}`}
        disabled={on && plan.days.length === 1} // one day at least
        onClick={() => set({ days: on ? plan.days.filter(d => d !== day) : [...plan.days, day] })}>{letter}</button>
    })}</div>}
    <div className="flex flex-wrap items-center gap-1.5 text-sm">
      {plan.mode === "days" && <Pick label={t("Interval")} value={plan.step} onChange={step => set({ step })}
        options={STEPS_OF.days.map(n => [n, t("{n} d", { n })])} />}
      {plan.mode === "month" && <><Pick label={t("Day of the month")} value={plan.day} onChange={day => set({ day })}
        options={upTo(31).map(d => [d + 1, d + 1])} /></>}
      {["days", "week", "month"].includes(plan.mode) && <Time {...plan} onChange={set} />}
      {plan.mode === "hours" && <>{steps("hours")} {t("minute")}
        <Pick label={t("Minute")} value={plan.minute} options={minutes(plan.minute)} onChange={minute => set({ minute })} /></>}
      {plan.mode === "minutes" && steps("minutes")}
    </div>
    {plan.mode === "custom" && <TextInput value={value} onChange={onChange} aria-label={t("Cron expression")}
      className="input input-sm w-full font-mono nodrag" />}
    <Next expression={value} />
  </>
}

/** The workflow whose end is waited for. */
export function FailureField({ value, onChange, own, workflows }) {
  const others = workflows.filter(w => w.id !== own)
  return <select className="select select-sm w-full nodrag" aria-label={t("Workflow")} value={value} onChange={event => onChange(event.target.value)}>
    <option value={ANY}>{t("Any workflow")}</option>
    {others.map(w => <option key={w.id} value={w.id}>{w.name} · #{w.id}</option>)}
    {value !== ANY && !others.some(w => String(w.id) === value) && <option value={value}>{t("Removed")}</option>}
  </select>
}

export function DateField({ value, onChange }) {
  const [day, time = "09:00"] = value.split("T")
  const [hour, minute] = time.split(":").map(Number)
  // A date half typed is worth nothing yet: it stays in the field.
  const [draft, setDraft] = useState(day)
  useEffect(() => setDraft(day), [day])
  const shortcuts = [["+1 h", () => local(3_600_000)], [t("Tomorrow"), () => morning({ in: 1 })], [weekday(1, "long"), () => morning({ weekday: 1 })]]
  return <>
    <div className="flex flex-wrap items-center gap-1.5 text-sm">
      <input type="date" aria-label={t("Day")} max="2999-12-31" className="input input-sm w-36 nodrag" value={draft} onChange={event => {
        setDraft(event.target.value)
        if (/^2\d{3}-/.test(event.target.value)) onChange(`${event.target.value}T${time}`)
      }} />
      <Time hour={hour} minute={minute} onChange={at => day && onChange(`${day}T${two(at.hour)}:${two(at.minute)}`)} />
    </div>
    <div className="flex gap-1">{shortcuts.map(([label, at]) =>
      <button key={label} className="btn btn-xs flex-1 nodrag" onClick={() => onChange(at())}>{label}</button>)}</div>
  </>
}
