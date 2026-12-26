import { settings, t } from "./settings.js"

export class ApiError extends Error {
  constructor(status, detail) {
    super(typeof detail === "string" ? detail : detail?.message ?? t("Error {status}.", { status }))
    this.status = status
    this.errors = detail?.errors ?? []
  }
}

export async function api(path, method = "GET", body) {
  let answer
  try {
    answer = await fetch(`/api/${path}`, {
      method, ...(body && { body: JSON.stringify(body), headers: { "content-type": "application/json" } }) })
  } catch {
    throw new ApiError(0, t("Tisserin does not answer."))
  }
  if (answer.status === 204) return null
  const data = await answer.json().catch(() => null)
  if (!answer.ok) throw new ApiError(answer.status, data?.detail)
  return data
}

const format = () => new Intl.DateTimeFormat(settings.lang === "en" ? "en-GB" : settings.lang, { // day first, 24 h
  timeZone: settings.timezone, weekday: "short", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })
export const when = date => date ? format().format(new Date(date)) : "—"
