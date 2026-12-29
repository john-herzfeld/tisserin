// Settings, Access: who comes in, people and tools, and the secrets the workers send.
import { useState } from "react"
import { api, when } from "./api.js"
import { Box, Field, Head, Open, Secret, Text } from "./box.jsx"
import { Uses } from "./home.jsx"
import { t } from "./settings.js"
import { isTouch } from "./touch.jsx"

const NAMES = { TISSERIN_PASSWORD_HASH: t("Password"), TISSERIN_PUBLIC_URL: t("Public address"), TISSERIN_OIDC_ISSUER: t("Company accounts"), TISSERIN_OIDC_CLIENT_ID: `${t("Company accounts")}: ${t("Client identifier")}`,
  TISSERIN_OIDC_CLIENT_SECRET: `${t("Company accounts")}: ${t("Client secret")}`, TISSERIN_OIDC_USERS: `${t("Company accounts")}: ${t("Who may enter")}` }
/** What a line of the history is about. */
export const about = name => NAMES[name]

const Part = ({ title, children }) => <div className="flex items-center justify-between gap-2 mt-4"><h2 className="font-semibold">{title}</h2>{children}</div>
const Lines = ({ children }) => <div className="overflow-x-auto"><table className="table table-sm config-table config-access"><tbody>{children}</tbody></table></div>
const Line = ({ name, detail, state, children }) => <tr><td className="c-name font-semibold whitespace-nowrap">{name}</td>
  <td className="c-more max-w-0 w-full"><div className="truncate" title={detail}><code>{detail}</code></div></td>
  <td className="c-side whitespace-nowrap">{state}</td><td className="c-act text-right whitespace-nowrap">{children}</td></tr>
const Under = ({ children }) => <tr className="is-box"><td colSpan="4">{children}</td></tr>
const Dot = ({ on, wrong, children }) => <><i className={`config-dot ${wrong ? "is-wrong" : on ? "is-fine" : ""}`} />{children}</>

function PasswordBox({ done, close }) {
  const [form, setForm] = useState({ password: "", again: "" })
  return <Box title={t("Password")} close={close} save={async () => {
    if (form.password !== form.again) throw new Error(t("The two passwords are different."))
    await api("access/password", "PUT", { password: form.password })
    await done()
  }}>
    <Field label={t("New password")}><Text label={t("New password")} type="password" autoComplete="new-password" autoFocus={!isTouch()} required minLength="10" value={form.password} change={password => setForm({ ...form, password })} /></Field>
    <Field label={t("Again")}><Text label={t("Again")} type="password" autoComplete="new-password" required value={form.again} change={again => setForm({ ...form, again })} /></Field>
  </Box>
}

function AccountsBox({ accounts, done, close }) {
  const [form, setForm] = useState({ issuer: accounts.issuer, client: accounts.client, users: accounts.users, secret: accounts.hasSecret ? null : "" })
  const field = (key, label, hint) => <Field label={label}><Text label={label} required placeholder={hint} value={form[key]} change={value => setForm({ ...form, [key]: value })} /></Field>
  return <Box title={t("Company accounts")} close={close} test={() => api("access/accounts/test", "POST", form)} save={async () => { await api("access/accounts", "PUT", form); await done() }}
    remove={accounts.issuer ? async () => { await api("access/accounts", "DELETE"); await done() } : null}>
    {field("issuer", t("Address"), "https://id.example.com")}
    {field("client", t("Client identifier"), "tisserin")}
    <Field label={t("Client secret")}><Secret label={t("Client secret")} saved={accounts.hasSecret} value={form.secret} change={secret => setForm({ ...form, secret })} /></Field>
    {field("users", t("Who may enter"), "ana@example.com, @example.org, bob")}
    <Field label={t("Redirect address")}><Text label={t("Redirect address")} readOnly value={accounts.back} change={() => {}} onFocus={event => event.target.select()} /></Field>
  </Box>
}

function AddressBox({ address, done, close }) {
  const [text, setText] = useState(address)
  return <Box title={t("Public address")} close={close} save={async () => { await api("access/address", "PUT", { address: text }); await done() }}>
    <Field label={t("Address")}><Text label={t("Address")} required placeholder="https://tisserin.example.com" value={text} change={setText} /></Field></Box>
}

/** The token is shown once, here. */
function TokenBox({ done, close }) {
  const [name, setName] = useState("")
  const [token, setToken] = useState(null)
  const [copied, setCopied] = useState(false)
  if (token) return <div className="config-box" role="status">
    <p className="text-sm">{t("Copy it now: it is not shown again.")}</p>
    <div className="flex gap-2"><input className="input input-sm w-full font-mono" readOnly aria-label={t("Token")} value={token} onFocus={event => event.target.select()} />
      {navigator.clipboard && <button className="btn btn-sm" onClick={() => navigator.clipboard.writeText(token).then(() => setCopied(true))}>{copied ? t("Copied") : t("Copy")}</button>}
      <button className="btn btn-primary btn-sm" onClick={close}>{t("Done")}</button></div>
  </div>
  return <Box title={t("New token")} close={close} keep save={async () => { const made = await api("access/tokens", "POST", { name }); await done(); setToken(made.token) }}>
    <Field label={t("Name")}><Text label={t("Name")} autoFocus={!isTouch()} required maxLength="80" placeholder="Grafana" value={name} change={setName} /></Field></Box>
}

const slugOf = name => name.toLowerCase().normalize("NFD").replace(/\p{M}/gu, "").replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60).replace(/-+$/, "")

function SecretBox({ item, done, close }) {
  const [form, setForm] = useState({ name: item?.name ?? "", url: item?.url ?? "", header: item?.header ?? "Authorization", value: item ? null : "" })
  const field = (key, label, rest) => <Field label={label}><Text label={label} required value={form[key]} change={value => setForm({ ...form, [key]: value })} {...rest} /></Field>
  const path = `access/secrets/${encodeURIComponent(item?.slug ?? (slugOf(form.name) || "-"))}`
  return <Box title={item?.name ?? t("Add a secret")} close={close} used={item?.used} test={() => api("access/secrets/test", "POST", { address: form.url })}
    save={async () => { await api(path, "PUT", { ...form, new: !item }); await done() }} remove={item && (async () => { await api(path, "DELETE"); await done() })}>
    {field("name", t("Name"), { maxLength: 80, autoFocus: !isTouch() })}
    {field("url", t("Sent only to"), { placeholder: "https://api.example.com/v1" })}
    {field("header", t("Header"))}
    <Field label={t("Value")}><Secret label={t("Value")} saved={!!item} value={form.value} change={value => setForm({ ...form, value })} hint="Bearer …" /></Field>
  </Box>
}

export function Access({ found: { access: a, editable }, reload }) {
  const [opened, setOpened] = useState(null)
  const [failure, setFailure] = useState("")
  const toggle = key => setOpened(opened === key ? null : key), box = { done: reload, close: () => setOpened(null) }
  const edit = (key, name, text) => <Open name={name} disabled={!editable} aria-expanded={opened === key} onClick={() => toggle(key)}>{text}</Open>
  const revoke = ({ id, name }) => confirm(t("Revoke “{name}”? What uses it no longer gets in.", { name })) && api(`access/tokens/${id}`, "DELETE").then(reload).then(() => setFailure(""), error => setFailure(error.message))
  return <>
    <Head title={t("Access")} />
    {failure && <p role="alert" className="text-error text-sm">{failure}</p>}
    <Part title={t("Sign-in")} />
    <Lines>
      <Line name={t("Password")} detail={a.password ? "••••••••" : ""} state={<Dot on={a.password}>{a.password ? t("On") : t("Not set")}</Dot>}>{edit("password", t("Password"), a.password ? t("Change") : t("Set up"))}</Line>
      {opened === "password" && <Under><PasswordBox {...box} /></Under>}
      {a.token && <Line name={t("Token")} detail="TISSERIN_TOKEN" state={<Dot on>{t("On")}</Dot>}><span className="config-fixed text-xs opacity-70">{t("Set at deployment")}</span></Line>}
      <Line name={t("Company accounts")} detail={a.accounts.issuer} state={<Dot on={a.accounts.issuer}>{a.accounts.issuer ? t("On") : t("Not set")}</Dot>}>{edit("accounts", t("Company accounts"), a.accounts.issuer ? t("Edit") : t("Set up"))}</Line>
      {opened === "accounts" && <Under><AccountsBox accounts={a.accounts} {...box} /></Under>}
      <Line name={t("Public address")} detail={a.address}>{edit("address", t("Public address"), t("Edit"))}</Line>
      {opened === "address" && <Under><AddressBox address={a.address} {...box} /></Under>}
    </Lines>
    <Part title={t("Tokens for your tools")}><button className="btn btn-primary btn-sm" onClick={() => setOpened("token")}>{t("New token")}</button></Part>
    {opened === "token" && <TokenBox {...box} />}
    <Lines>
      {a.tokens.map(token => <Line key={token.id} name={token.name} detail={`tis_••••${token.hint}`} state={<Dot on={token.used_at}>{token.used_at ? when(token.used_at) : t("Never used")}</Dot>}>
        <button className="btn btn-xs" aria-label={t("Revoke {name}", { name: token.name })} onClick={() => revoke(token)}>{t("Revoke")}</button></Line>)}
      {a.sharedToken && <Line name={t("Shared token")} detail="TISSERIN_WEBHOOK_TOKEN" state={<Dot on>{t("On")}</Dot>}><span className="config-fixed text-xs opacity-70">{t("Set at deployment")}</span></Line>}
    </Lines>
    <Part title={t("Secrets")}><button className="btn btn-primary btn-sm" disabled={!a.canKeep} title={a.canKeep ? undefined : t("No worker can keep a secret yet.")} onClick={() => setOpened("secret")}>{t("Add a secret")}</button></Part>
    {opened === "secret" && <SecretBox {...box} />}
    <Lines>{a.secrets.flatMap(item => {
      const key = `secret ${item.slug}`
      return [<Line key={key} name={item.name} detail={item.url} state={item.lost ? <Dot wrong>{t("Type it again")}</Dot> : <Uses names={item.used} />}><Open name={item.name} aria-expanded={opened === key} onClick={() => toggle(key)} /></Line>,
        opened === key && <Under key={`${key} box`}><SecretBox item={item} {...box} /></Under>]
    })}</Lines>
  </>
}
