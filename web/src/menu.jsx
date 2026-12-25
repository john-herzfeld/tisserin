import { useEffect, useRef, useState } from "react"
import { FAMILIES } from "./graph.js"
import { t } from "./settings.js"
import { isTouch } from "./touch.jsx"

const plain = text => text.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase()

/** The add menu, as in Blender: a search, and a submenu for each family. */
export function AddMenu({ x, y, families, pick, close }) {
  const [query, setQuery] = useState("")
  const [open, setOpen] = useState(null)
  const hovered = useRef(null) // the family a mouse has just opened by passing over it: the first click leaves it open
  const root = useRef(null)
  const search = useRef(null)
  useEffect(() => { if (!isTouch()) search.current.focus() }, []) // with a finger, the keyboard would hide the menu
  const shown = families.filter(([, items]) => items.length)
  const matches = query.trim() ? shown.flatMap(([family, items]) => items.map(item => ({ ...item, family })))
    .filter(item => plain(`${item.label} ${FAMILIES[item.family].label}`).includes(plain(query.trim()))) : null
  const left = Math.max(8, Math.min(x, window.innerWidth - 232))
  const top = Math.max(8, Math.min(y, window.innerHeight - 260))
  const flipped = left + 224 + 240 > window.innerWidth

  const onKeyDown = event => {
    event.stopPropagation()
    if (event.key === "Escape") return close()
    if (event.key === "Enter" && event.target === search.current) {
      if (matches?.length) pick(matches[0])
      return
    }
    if (event.key === "ArrowRight" && event.target.dataset.family) {
      event.preventDefault()
      setOpen(event.target.dataset.family)
      return requestAnimationFrame(() => root.current?.querySelector("[data-submenu] button")?.focus())
    }
    if (event.key === "ArrowLeft" && event.target.closest("[data-submenu]"))
      return root.current.querySelector(`[data-family="${open}"]`).focus()
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key]
    if (!step) return
    event.preventDefault()
    const list = event.target.closest("[data-submenu]")
      ? [...root.current.querySelectorAll("[data-submenu] button")]
      : [search.current, ...root.current.querySelectorAll("[data-entry]")]
    list[(list.indexOf(event.target) + step + list.length) % list.length]?.focus()
  }
  const toggle = family => {
    setOpen(open === family && hovered.current !== family ? null : family)
    hovered.current = null
  }
  const Item = ({ item, ...rest }) => (
    <li role="none"><button role="menuitem" className="truncate block w-full text-left" onClick={() => pick(item)} {...rest}>{item.label}</button></li>)

  return <>
    <div className="fixed inset-0 z-40" onPointerDown={close} onContextMenu={event => { event.preventDefault(); close() }} />
    <div ref={root} role="menu" aria-label={t("Add a node")} className="add-menu" style={{ left, top }} onKeyDown={onKeyDown}>
      <p className="px-2 pt-1 text-xs font-semibold opacity-70">{t("Add")}</p>
      <input ref={search} className="input input-xs w-full my-1" aria-label={t("Search for a node")} placeholder={t("Search…")}
        value={query} onChange={event => setQuery(event.target.value)} />
      {matches ? <ul className="menu menu-sm p-0 w-full max-h-52 overflow-y-auto flex-nowrap">
        {matches.map(item => <Item key={`${item.type}:${item.value}`} item={item} data-entry="" />)}
        {!matches.length && <li className="p-2 text-xs opacity-70">{t("No result")}</li>}
      </ul> : <ul className="menu menu-sm p-0 w-full">
        {shown.map(([family, items]) => <li key={family} role="none" className="relative" onPointerEnter={event => {
          if (event.pointerType !== "mouse" || open === family) return // a finger "enters" too, just before its click
          hovered.current = family
          setOpen(family)
        }}>
          <button role="menuitem" aria-haspopup="menu" aria-expanded={open === family} data-entry="" data-family={family} onClick={() => toggle(family)}>
            <span className="size-2.5 rounded-xs" style={{ background: FAMILIES[family].color }} />
            <span className="flex-1 text-left">{FAMILIES[family].label}</span><span aria-hidden="true" className="menu-arrow">▸</span>
          </button>
          {open === family && <ul role="menu" aria-label={FAMILIES[family].label} data-submenu=""
            className={`add-submenu ${flipped ? "right-full" : "left-full"}`}>
            {items.map(item => <Item key={`${item.type}:${item.value}`} item={item} />)}
          </ul>}
        </li>)}
      </ul>}
    </div>
  </>
}
