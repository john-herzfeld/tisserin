// The theme is chosen for this browser; without a choice, it is the one of the system.
const STORE = "tisserin-theme", NAMES = { light: "plan", dark: "plan-dark" }

export function theme() {
  try { return localStorage.getItem(STORE) in NAMES ? localStorage.getItem(STORE) : "" } catch { return "" }
}
export function applyTheme(chosen = theme()) {
  if (chosen) document.documentElement.dataset.theme = NAMES[chosen]
  else delete document.documentElement.dataset.theme
}
export function chooseTheme(chosen) {
  try { chosen ? localStorage.setItem(STORE, chosen) : localStorage.removeItem(STORE) } catch { /* it lasts as long as the page */ }
  applyTheme(chosen)
}
