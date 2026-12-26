const PATHS = {
  // the families
  trigger: <path d="M3 2l10 6-10 6z" />,
  source: <><circle cx="8" cy="8" r="5.5" /><circle cx="8" cy="8" r="1.2" fill="currentColor" /></>,
  actionable: <path d="M2.5 2.5h11v11h-11zM2.5 2.5l11 11M13.5 2.5l-11 11" />,
  write: <path d="M2.5 3.5h11M2.5 8h11M2.5 12.5h7" />,
  flow: <path d="M8 1.5L14.5 8 8 14.5 1.5 8z" />,
  values: <path d="M2 2h12v12H2zM8 2v12M2 8h12" />,
  text: <path d="M2.5 3h11M8 3v10.5" />,
  run: <path d="M4 2.5v11l9-5.5z" />,
  open: <path d="M9 2.5h4.5V7M13.5 2.5 7.5 8.5M6 3.5H2.5v10h10V10" />,
  power: <path d="M8 1.5v6M4.2 4a5.5 5.5 0 1 0 7.6 0" />,
  duplicate: <path d="M5.5 5.5h8v8h-8zM10.5 5.5v-3h-8v8h3" />,
  trash: <path d="M2.5 4h11M6 4V2.5h4V4M4 4l.6 9.5h6.8L12 4M6.7 6.5v4.5M9.3 6.5v4.5" />,
  undo: <path d="M6 2.5 2.5 6 6 9.5M2.5 6h7a4 4 0 0 1 0 8H6" />,
  redo: <path d="M10 2.5 13.5 6 10 9.5M13.5 6h-7a4 4 0 0 0 0 8H10" />,
  workflow: <path d="M2 2h5v5H2zM9 9h5v5H9zM4.5 7v2a2.5 2.5 0 0 0 2.5 2.5h2" />,
  pen: <path d="M2.5 13.5h3l8-8-3-3-8 8zM9 4l3 3" />,
  warning: <path d="M8 2 1.5 13.5h13zM8 6.5v3M8 11.5v.1" />,
  settings: <path d="M2 4.5h6M12 4.5h2M2 11.5h2M8 11.5h6M10 2.5v4M6 9.5v4" />,
  close: <path d="m3.5 3.5 9 9M12.5 3.5l-9 9" />,
}
export const Icon = ({ name, className = "size-4", style }) => <svg className={className} style={style} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{PATHS[name]}</svg>
