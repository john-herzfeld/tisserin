# Changes

## Unreleased

- A node whose address cannot be reached says why while Tisserin tries again, instead of only *Queued*.

## 0.2.1

- **Signals** named `grafana.…` are now in the Trigger menu, like the others. Only `grafana.alert` is reserved, for the Alert trigger.

## 0.2.0

Everything is set up in the browser: `docker compose up -d`, and no file to write.

- **First visit**: choose a password. The setup code is in `docker compose logs web`.
- **Settings, Access**: the password, the accounts of your company (tried before they are saved), the public address, a token for each tool, and the secrets of the HTTP nodes.
- **Secrets** are locked with a key that only the workers have: they can be replaced, never read back.
- The keys that encrypt are made at the first start, in two volumes.
- `python -m tisserin password` chooses a new password when nobody can sign in any more.

### From 0.1.0

Take the new `docker-compose.yml`, then `docker compose up -d`. What your `.env` and `worker.env` hold is copied the first time; from then on, Settings decides, sign-in and public address included.

- With `TISSERIN_TOKEN` or company accounts, you sign in as before.
- Without them, choose a password on the first visit. Tools that sent signals without a token now need one: Settings, Access.

## 0.1.0

First version.
