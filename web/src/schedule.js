// The usual rhythms of a cron, as simple settings. Anything else stays an expression to write.
import { settings } from "./settings.js"

const plain = (text, low, high) => /^\d{1,2}$/.test(text) && +text >= low && +text <= high ? +text : null
const every = (text, from) => text.match(new RegExp(`^(?:\\*|${from})/(\\d{1,2})$`))?.[1]
export const STEPS_OF = { minutes: [5, 10, 15, 20, 30], hours: [1, 2, 3, 4, 6, 8, 12], days: [1, 2, 3, 4, 5, 7, 10, 14, 15] }

function weekdays(text) {
  const days = new Set()
  for (const part of text.split(",")) {
    const [, from, to = from] = part.match(/^([0-7])(?:-([0-7]))?$/) ?? []
    if (from === undefined || +to < +from) return null
    for (let day = +from; day <= +to; day++) days.add(day % 7)
  }
  return [...days].sort()
}

/** { mode, minute, hour, step, days, day } ; mode "custom" when it is not a usual rhythm. */
export function parseCron(expression) {
  const custom = { mode: "custom" }
  const fields = expression.trim().split(/\s+/)
  if (fields.length !== 5) return custom
  const [m, h, dom, month, dow] = fields
  if (month !== "*") return custom
  const anyDay = dom === "*" && dow === "*"
  if (h === "*" && anyDay && STEPS_OF.minutes.includes(+every(m, 0))) return { mode: "minutes", step: +every(m, 0) }
  const minute = plain(m, 0, 59)
  if (minute === null) return custom
  const hours = h === "*" ? 1 : +every(h, 0)
  if (anyDay && STEPS_OF.hours.includes(hours)) return { mode: "hours", step: hours, minute }
  const hour = plain(h, 0, 23)
  if (hour === null) return custom
  if (dow === "*") {
    const step = dom === "*" ? 1 : +every(dom, 1)
    if (STEPS_OF.days.includes(step)) return { mode: "days", step, minute, hour }
    const day = plain(dom, 1, 31)
    return day === null ? custom : { mode: "month", day, minute, hour }
  }
  const days = dom === "*" ? weekdays(dow) : null
  return days ? { mode: "week", days, minute, hour } : custom
}

export function buildCron({ mode, minute = 0, hour = 9, step = 1, days = [1, 2, 3, 4, 5], day = 1 }) {
  if (mode === "minutes") return `*/${step} * * * *`
  if (mode === "hours") return `${minute} ${step === 1 ? "*" : `*/${step}`} * * *`
  if (mode === "days") return `${minute} ${hour} ${step === 1 ? "*" : `*/${step}`} * *`
  if (mode === "week") return `${minute} ${hour} * * ${days.length ? [...days].sort().join() : "*"}`
  return `${minute} ${hour} ${day} * *`
}

/** A moment in the configured time zone, as it is saved: YYYY-MM-DDTHH:MM. */
export const local = (offset = 0) => new Date(Date.now() + offset).toLocaleString("sv-SE", { timeZone: settings.timezone }).slice(0, 16).replace(" ", "T")

/** The day wanted, at 9: in n days, or the next given weekday (1: Monday). */
export function morning({ in: days = 1, weekday }) {
  const day = new Date(`${local().slice(0, 10)}T12:00:00Z`)
  if (weekday !== undefined) days = (weekday - day.getUTCDay() + 7) % 7 || 7
  day.setUTCDate(day.getUTCDate() + days)
  return `${day.toISOString().slice(0, 10)}T09:00`
}
