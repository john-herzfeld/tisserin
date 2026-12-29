// What the server says once, before the editor is loaded: the language, and what this installation offers.
export const settings = { lang: "en", messages: {}, sso: false, token: false, password: false, setup: false, address: "", timezone: "UTC", agents: [], signals: [], actions: [], calendars: [], databases: [], groups: [], calls: [], pluginProblems: [], alerts: false, logs: false, metrics: false, kafka: false, logLabel: "container" }

/** The text in the configured language. The key is the English text; {names} are replaced. */
export const t = (text, values = {}) =>
  (settings.messages[text] ?? text).replace(/\{(\w+)\}/g, (all, name) => name in values ? values[name] : all)
