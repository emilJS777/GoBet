# Deployment

- Manifest: `strukdeploy.json`; container port `8000`; planned domain `gobet.app.struk.ai`.
- Persistent SQLite path in production: `/data/gobet.db` (workspace volume). Root entrypoint fixes mounted-volume ownership, then drops privileges to `gobet` before Uvicorn.
- One Uvicorn worker is intentional: realtime index/cache are process-local.
- Outbound provider WebSocket requires workspace `full` egress. Incoming WebSocket is supported by the workspace edge; app heartbeat is 20 seconds.
- `INGEST_TOKEN` is empty by default, so external write ingestion is disabled. API keys must be configured as deployment secrets, never committed.
- Redeploy fetches the selected branch HEAD and rebuilds the image; it is not a plain restart. Persistent volume is retained.

After every deploy/redeploy verify `/api/v1/health`, `/api/v1/opportunities`, `/api/v1/bookmakers/catalog`, root UI and `WS /api/v1/stream`.
