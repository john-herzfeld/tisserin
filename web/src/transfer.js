import { fromFlow } from "./graph.js"
import { t } from "./settings.js"

/** Downloads what is on the screen. It holds texts and names of tools, no secret: those stay in the environment. */
export function exported({ name, nodes, edges }) {
  const content = JSON.stringify({ tisserin: 1, name, ...fromFlow(nodes, edges) }, null, 2)
  const link = document.createElement("a")
  link.href = URL.createObjectURL(new Blob([content], { type: "application/json" }))
  link.download = `${name.trim().replace(/[^\p{L}\p{N}]+/gu, "-") || "workflow"}.json`
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 60_000)
}

export function parseExport(text) {
  let found
  try { found = JSON.parse(text) } catch { /* said below */ }
  if (found?.tisserin !== 1) throw new Error(t("This file is not a Tisserin workflow."))
  const { name, graph, layout } = found
  if (!graph?.nodes?.length) throw new Error(t("This workflow is empty."))
  return { name, graph, layout }
}

export async function copyAddress(address) {
  try {
    await navigator.clipboard.writeText(address)
    return true
  } catch { // browsers only copy over https or on localhost
    prompt(t("Address"), address)
    return false
  }
}
