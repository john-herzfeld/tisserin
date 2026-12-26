import { useEffect, useRef, useState } from "react"
import { FAMILIES, familyOf } from "./graph.js"
import { Icon, iconOf } from "./icons.jsx"
import { t } from "./settings.js"
import { isTouch } from "./touch.jsx"

const plain = text => text.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase()

/** The add menu: every node, and a search that also finds what can be chosen in them. */
export function AddMenu({ x, y, families, ready, pick, close }) {
  const [query, setQuery] = useState("")
  const root = useRef(null)
  const search = useRef(null)
  useEffect(() => { if (!isTouch()) search.current.focus() }, []) // with a finger, the keyboard would hide the menu
  const shown = families.filter(([, items]) => items.length)
  const wanted = plain(query.trim())
  const matches = wanted ? [...shown.flatMap(([title, items]) => items.map(item => ({ ...item, group: title }))), ...ready]
    .filter(item => plain(`${item.label} ${item.group ?? item.hint}`).includes(wanted)) : null
  const left = Math.max(8, Math.min(x, window.innerWidth - 632))
  const top = Math.max(8, Math.min(y, window.innerHeight - 440))

  const onKeyDown = event => {
    event.stopPropagation()
    if (event.key === "Escape") return close()
    if (event.key === "Enter" && event.target === search.current) {
      if (matches?.length) pick(matches[0])
      return
    }
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key]
    if (!step) return
    event.preventDefault()
    const list = [search.current, ...root.current.querySelectorAll("[data-entry]")]
    list[(list.indexOf(event.target) + step + list.length) % list.length]?.focus()
  }
  const Item = ({ item }) => (
    <li role="none" className={item.type === "linked" ? "add-group" : undefined}><button role="menuitem" title={item.type === "linked" ? t("Linked: follows the group") : undefined} className="flex items-center gap-2 w-full text-left" data-entry="" onClick={() => pick(item)}>
      <Icon name={iconOf(item.type, item.value)} className="size-3.5 shrink-0" style={{ color: FAMILIES[familyOf(item.type)].color }} /><span className="truncate flex-1">{item.label}</span>{item.type === "linked" ? <Icon name="link" className="size-3.5 opacity-60" /> : item.hint && <small className="opacity-60">{item.hint}</small>}</button>
      {item.type === "linked" && <button role="menuitem" className="add-copy" data-entry="" aria-label={t("Copy {name}", { name: item.label })} title={t("Copy its nodes")} onClick={() => pick({ ...item, copied: true })}><Icon name="duplicate" className="size-3.5" /></button>}</li>)

  return <>
    <div className="fixed inset-0 z-40" onPointerDown={close} onContextMenu={event => { event.preventDefault(); close() }} />
    <div ref={root} role="menu" aria-label={t("Add a node")} className="add-menu" style={{ left, top, maxHeight: `calc(100dvh - ${top + 8}px)` }} onKeyDown={onKeyDown}>
      <p className="px-2 pt-1 text-xs font-semibold opacity-70">{t("Add")}</p>
      <input ref={search} className="input input-xs w-full my-1" aria-label={t("Search for a node")} placeholder={t("Search…")}
        value={query} onChange={event => setQuery(event.target.value)} />
      {matches ? <ul className="menu menu-sm p-0 w-full">
        {matches.map(item => <Item key={`${item.type}:${item.value}`} item={item} />)}
        {!matches.length && <li className="p-2 text-xs opacity-70">{t("No result")}</li>}
      </ul> : <div className="add-families">
        {shown.map(([title, items]) => <section key={title} role="group" aria-label={title}>
          <h3>{title}</h3>
          <ul role="none" className="menu menu-sm p-0 w-full">{items.map(item => <Item key={`${item.type}:${item.value}`} item={item} />)}</ul>
        </section>)}
      </div>}
    </div>
  </>
}
