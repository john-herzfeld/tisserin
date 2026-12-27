import { settings } from "./settings.js"

/** One drawing for each idea, the same wherever it is shown: menu, node, list, settings. */
const PATHS = {
  // What starts
  trigger: <path d="M9 1.5 3.5 9H8l-1 5.5L12.5 7H8z" />,
  time: <><circle cx="8" cy="8" r="6" /><path d="M8 4.5V8l2.5 1.5" /></>,
  calendar: <path d="M2.5 3.5h11v10h-11zM2.5 6.5h11M5.5 2v2.5M10.5 2v2.5" />,
  click: <path d="M3.5 2.5 13 7.5l-4 1.4L7 13z" />,
  signal: <><circle cx="4" cy="12" r="1" /><path d="M3 7.5A5.5 5.5 0 0 1 8.5 13M3 3a10 10 0 0 1 10 10" /></>,
  alert: <path d="M3 11.5h10L11.5 10V7a3.5 3.5 0 0 0-7 0v3zM6.8 14h2.4" />,
  message: <path d="M2.5 3h11v8H7l-3 2.5V11H2.5z" />,
  // What works
  agent: <path d="M3 5.5h10v7.5H3zM8 5.5V2.5M6 8.5v1.2M10 8.5v1.2M1 8v2.5M15 8v2.5" />,
  action: <path d="M13.8 4.6a3.4 3.4 0 0 1-4.6 4L5 12.9A1.35 1.35 0 0 1 3.1 11l4.3-4.2a3.4 3.4 0 0 1 4-4.6L9.4 4.300l.4 1.9 1.9.4z" />,
  mail: <path d="M2 3.5h12v9H2zM2 4.500l6 4.5 6-4.5" />,
  source: <><circle cx="8" cy="8" r="5.5" /><circle cx="8" cy="8" r="1.2" fill="currentColor" /></>,
  database: <path d="M3 4c0-1.100 2.200-2 5-2s5 .9 5 2-2.200 2-5 2-5-.9-5-2zM3 4v8c0 1.100 2.200 2 5 2s5-.9 5-2V4M3 8c0 1.100 2.200 2 5 2s5-.9 5-2" />,
  logs: <path d="M2.5 3.500h11M2.5 6.500h8M2.5 9.500h11M2.5 12.500h6" />,
  metric: <path d="M2.5 2.500v11h11M5 10l2.5-3 2 1.500L13 4.5" />,
  // What is written
  prompt: <path d="M3 4 7 8l-4 4M8.5 12H13" />,
  text: <path d="M2.5 3h11M8 3v10.5" />,
  json: <path d="M6 2.500H5A1.5 1.5 0 0 0 3.5 4v2.500L2 8l1.5 1.500V12A1.5 1.5 0 0 0 5 13.500h1M10 2.500h1A1.5 1.5 0 0 1 12.5 4v2.500L14 8l-1.5 1.500V12a1.5 1.5 0 0 1-1.5 1.500h-1" />,
  schema: <path d="M2.5 3.500h5M7 8h6.500M7 12.500h6.500M4 3.500v9h3M4 8h3" />,
  note: <path d="M2.5 2.500h11v7l-4 4h-7zM13.5 9.500h-4v4" />,
  // Where it goes
  branch: <path d="M2 8h4l4-4h3.500M6 8l4 4h3.500M11.5 2l2 2-2 2M11.5 10l2 2-2 2" />,
  union: <path d="M2.5 4H6l4 4h3.500M2.5 12H6l4-4M11.5 6l2 2-2 2" />,
  loop: <path d="M12.5 6a5 5 0 0 0-9 0M3.5 10a5 5 0 0 0 9 0M12.8 2.500V6H9.300M3.2 13.500V10h3.5" />,
  collect: <path d="M2.5 4H7M2.5 8H7M2.5 12H7M10 3h3v10h-3" />,
  preview: <><path d="M1.5 8S4 3.5 8 3.5 14.5 8 14.5 8 12 12.5 8 12.5 1.5 8 1.5 8z" /><circle cx="8" cy="8" r="1.8" /></>,
  // Values and texts
  number: <path d="M6.5 2.5 5 13.500M11 2.5 9.5 13.500M3 6h10.500M2.5 10H13" />,
  math: <path d="M2.5 5h4M4.5 3v4M9.5 5h4M9.5 11h4M3 9.500l3 3M6 9.500l-3 3" />,
  toggle: <><path d="M5 4.500h6a3.5 3.5 0 0 1 0 7H5a3.5 3.5 0 0 1 0-7z" /><circle cx="11" cy="8" r="1.3" /></>,
  key: <><circle cx="5" cy="11" r="2.8" /><path d="M7 9l6-6M10.5 5.500l2 2" /></>,
  split: <path d="M2 8h3.500M10.5 8H14M8 2.500v11" />,
  strip: <path d="M2.5 3v10M13.5 3v10M5.5 8h5" />,
  replace: <path d="M3 5.500h9M9.5 3 12 5.5 9.5 8M13 10.500H4M6.5 8 4 10.5 6.5 13" />,
  search: <><circle cx="7" cy="7" r="4.5" /><path d="m10.5 10.5 3.5 3.5" /></>,
  length: <path d="M1.5 5.500h13v5h-13zM4.5 5.500v2M8 5.500v2.500M11.5 5.500v2" />,
  count: <path d="M3.5 3v10M6.5 3v10M9.5 3v10M12.5 3v10M1.5 11l13-6" />,
  // Workflows and groups
  workflow: <path d="M2 2h5v5H2zM9 9h5v5H9zM4.5 7v2a2.5 2.5 0 0 0 2.5 2.500h2" />,
  group: <path d="M1.5 4.500v-3h3M11.5 1.500h3v3M14.5 11.500v3h-3M4.5 14.500h-3v-3M4.5 4.500h3.500V8H4.500zM8 8h3.500v3.500H8z" />,
  input: <path d="M8 2.500h5.500v11H8M2 8h7.500M7 5.5 9.5 8 7 10.5" />,
  output: <path d="M8 2.500H2.500v11H8M6 8h7.500M11 5.5 13.5 8 11 10.5" />,
  link: <path d="M6.5 9.500l3-3M7.5 4.500l1-1a2.83 2.83 0 0 1 4 4l-1 1M8.5 11.500l-1 1a2.83 2.83 0 0 1-4-4l1-1" />,
  unlink: <path d="M7.5 4.500l1-1a2.83 2.83 0 0 1 4 4l-1 1M8.5 11.500l-1 1a2.83 2.83 0 0 1-4-4l1-1M3 3l1.5 1.500M13 13l-1.5-1.5" />,
  // What one does
  add: <path d="M8 3v10M3 8h10" />,
  run: <path d="M4 2.500v11l9-5.500z" />,
  open: <path d="M9 2.500h4.500V7M13.5 2.5 7.5 8.500M6 3.500H2.500v10h10V10" />,
  power: <path d="M8 1.500v6M4.2 4a5.5 5.5 0 1 0 7.6 0" />,
  duplicate: <path d="M5.5 5.500h8v8h-8zM10.5 5.500v-3h-8v8h3" />,
  trash: <path d="M2.5 4h11M6 4V2.500h4V4M4 4l.6 9.500h6.800L12 4M6.7 6.500v4.500M9.3 6.500v4.5" />,
  undo: <path d="M6 2.5 2.5 6 6 9.500M2.5 6h7a4 4 0 0 1 0 8H6" />,
  redo: <path d="M10 2.5 13.5 6 10 9.500M13.5 6h-7a4 4 0 0 0 0 8H10" />,
  tidy: <path d="M2 2.500v11M5 4h6v2.500H5zM5 9.500h9V12H5z" />,
  download: <path d="M8 2v7.500M5 6.500l3 3 3-3M2.5 13.500h11" />,
  upload: <path d="M8 9.500V2M5 5l3-3 3 3M2.5 13.500h11" />,
  pen: <path d="M2.5 13.500h3l8-8-3-3-8 8zM9 4l3 3" />,
  close: <path d="m3.5 3.5 9 9M12.5 3.500l-9 9" />,
  next: <path d="m6 3 5 5-5 5" />,
  back: <path d="m10 3-5 5 5 5" />,
  // The rest
  warning: <path d="M8 2 1.5 13.500h13zM8 6.500v3M8 11.500v.1" />,
  settings: <path d="M2 4.500h6M12 4.500h2M2 11.500h2M8 11.500h6M10 2.500v4M6 9.500v4" />,
  service: <path d="M5.5 1.500v3.500M10.5 1.500v3.500M3.5 5h9v3a4.5 4.5 0 0 1-9 0zM8 12.500v2" />,
  history: <path d="M2.5 3v3.500H6M2.8 6.500a5.5 5.5 0 1 1-.2 2.500M8 5v3l2 1.5" />,
  server: <path d="M2.5 2.500h11V7h-11zM2.5 9h11v4.500h-11zM5 4.800v.1M5 11.200v.1" />,
}
/** What a node is about, whatever its family. */
const OF = { cron: "time", date: "time", event: "calendar", button: "click", failure: "workflow", kafka: "message", dbrows: "database", dbread: "database", dbwrite: "database", integer: "number", tojson: "json", http: "link", if: "branch", foreach: "loop", bool: "toggle", keyvalue: "key", contains: "search", linked: "group", in: "input", out: "output", call: "workflow", actionable: "action" }
export const iconOf = (type, value = "") => type === "action" ? settings.actions.find(a => a.name === value)?.icon ?? "action" : OF[type] ?? type
export const Icon = ({ name, className = "size-4", style }) => <svg className={className} style={style} data-icon={name} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{PATHS[name]}</svg>
