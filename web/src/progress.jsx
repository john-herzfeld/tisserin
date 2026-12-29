import { settings, t } from "./settings.js"

export const STEPS = {
  waiting: [t("Waiting"), "badge-queued"], queued: [t("Queued"), "badge-queued"], sent: [t("Running"), "badge-info badge-running"],
  done: [t("Done"), "badge-success"], failed: [t("Failed"), "badge-error"], skipped: [t("Stopped"), "badge-ghost"] }
const TELLING = ["sent", "queued", "waiting", "failed", "done", "skipped"] // what a node that ran several times says first

/** Where a node is, from its steps in a run: the server gives the last ones of each status, and how many there are. */
export function progressOf(steps) {
  if (!steps.length) return null
  const counts = {}
  for (const s of steps) counts[s.status] = s.count ?? (counts[s.status] ?? 0) + 1
  const n = status => counts[status] ?? 0
  const status = TELLING.find(n)
  return { step: steps.findLast(s => s.status === status), error: steps.findLast(s => s.status === "failed" && s.error)?.error, retrying: steps.findLast(s => s.retrying)?.retrying, done: n("done"), failed: n("failed"), skipped: n("skipped"), sent: n("sent"),
    queued: n("queued") + n("waiting"), over: n("done") + n("failed") + n("skipped"), total: Object.values(counts).reduce((a, b) => a + b, 0) }
}

export const number = n => n.toLocaleString(settings.lang)

function Bar({ of }) {
  return <div className="progress-bar" role="progressbar" aria-valuenow={of.over} aria-valuemin={0} aria-valuemax={of.total}>
    {["done", "failed", "skipped", "sent"].map(part => of[part] > 0 && <i key={part} className={`is-${part}`} style={{ width: `${of[part] / of.total * 100}%` }} />)}</div>
}
const Failed = ({ of }) => of.failed > 0 && <span className="text-error font-semibold">{t("{n} failed", { n: number(of.failed) })}</span>

/** At the bottom of a node that runs several times. The total is what has reached it so far. */
export function NodeProgress({ of }) {
  return <div className="node-progress"><Bar of={of} />
    <p><span>{t("{n} of {total}", { n: number(of.over), total: number(of.total) })}</span>
      <span className="flex gap-2"><Failed of={of} />{of.queued > 0 && <span className="opacity-70">{t("{n} queued", { n: number(of.queued) })}</span>}</span></p></div>
}

/** The same, on a line of the runs. */
export const LineProgress = ({ of }) => <span className="line-progress"><Bar of={of} />{number(of.over)} / {number(of.total)}<Failed of={of} /></span>
