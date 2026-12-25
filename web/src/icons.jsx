const PATHS = {
  run: <path d="M4 2.5v11l9-5.5z" fill="currentColor" />,
  open: <path d="M9 2.5h4.5V7M13.5 2.5 7.5 8.5M6 3.5H2.5v10h10V10" />,
  power: <path d="M8 1.5v6M4.2 4a5.5 5.5 0 1 0 7.6 0" />,
  duplicate: <path d="M5.5 5.5h8v8h-8zM10.5 5.5v-3h-8v8h3" />,
  trash: <path d="M2.5 4h11M6 4V2.5h4V4M4 4l.6 9.5h6.8L12 4M6.7 6.5v4.5M9.3 6.5v4.5" />,
  close: <path d="m3.5 3.5 9 9M12.5 3.5l-9 9" />,
}
export const Icon = ({ name, className = "size-4" }) => <svg className={className} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{PATHS[name]}</svg>
