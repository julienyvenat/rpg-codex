# rpg-codex

Service de la plateforme JDR (dossier racine `/home/julieny/rpg-platform`). Spec : [docs/spec-v1.md](docs/spec-v1.md).

Socle métier et migration explicite : [docs/storage.md](docs/storage.md).
Les façades métier seront livrées après la politique de visibilité ; le
diagnostic et le SSO existants ne donnent aucun accès brut aux tables.

## Installation

```sh
python3.10 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest
.venv/bin/rpg-codex serve      # http://127.0.0.1:8000 : /healthz, /api/docs, /mcp
.venv/bin/rpg-codex mcp        # MCP en stdio
```
