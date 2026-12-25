# Contributing

```sh
docker compose -f docker-compose.test.yml run --rm --build test   # the engine, with a real Postgres and Kafka
docker compose -f docker-compose.test.yml down -v
(cd web && npm ci && npm test)                                    # the editor
python scripts/check_locales.py                                   # the translations
```

- `tisserin/graph.py`: what a workflow is, and its checks. `engine.py`: running it. `tools.py`: agents and actions. `monitoring.py`: Grafana, Loki, Prometheus. `calendars.py`: calendars. `app.py`: the API.
- `web/src/`: the editor. `graph.js` is its model, `nodes.jsx` a node.
- A node does one thing, with names of one to three words. No documentation in the interface: if it needs explaining, make it simpler.
- Texts are in English in the code, inside `t()`, or `said()` for what agents and actions read. The interface is only in English for now; `tisserin/locales/fr.json` translates the second kind.
- There are no migrations yet: `schema.sql` creates what is missing at start.
