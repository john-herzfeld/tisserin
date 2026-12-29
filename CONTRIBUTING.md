# Contributing

```sh
docker compose -f docker-compose.test.yml run --rm --build test   # the engine, with real Postgres, MySQL, MariaDB and Kafka
docker compose -f docker-compose.test.yml down -v
(cd web && npm ci && npm test)                                    # the editor
python scripts/check_locales.py                                   # the translations
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build   # Tisserin, built from this code
```

- `tisserin/graph.py`: what a workflow is, and its checks. `monitoring.py`: Grafana, Loki, Prometheus. `calendars.py`: calendars. `databases.py`: what is asked of a database; `watches.py`: when to look for new rows.
- Three programs, which only meet in `queues.py`. `app.py`, the web, runs nothing: `triggers.py` and `listeners.py` put what arrives in the inbox. `engine.py` runs the workflows and never talks to the outside: `orders.py` writes what it asks for. `worker.py` does it with `tools.py`, and knows nothing of workflows. A test checks that none imports what is not its business.
- `web/src/`: the editor. `graph.js` is its model, `nodes.jsx` a node.
- `access.py`: who comes in. `settings.py`: the settings in the database, encrypted. `vault.py`: the secrets only the workers can open. `keys.py`: the keys of both.
- A node does one thing, with names of one to three words. No documentation in the interface: if it needs explaining, make it simpler.
- Texts are in English in the code, inside `t()`, or `said()` for what agents and actions read. The interface is only in English for now; `tisserin/locales/fr.json` translates the second kind.
- There are no migrations yet: `schema.sql` creates what is missing at start.
- To release: write the version in `tisserin/__init__.py`, `docker-compose.yml`, `.env.example` and the README, and what changed in `CHANGELOG.md`, then push the tag `v<version>`. The image and the release are published once the tests pass.
