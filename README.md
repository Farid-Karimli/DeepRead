# Concord

Bridging the gap between academic papers and their implementations. Upload a research PDF (or provide a link); Concord locates the paper’s GitHub repository, segments the document with PaperMage, and uses an LLM agent to map key sections to code. The web UI shows the PDF next to the repo: section highlights link paper regions to implementation snippets, and you can select text in the paper or code in the repo to request on-demand mappings. Results are cached in Supabase so repeat visits load quickly.

## Get Started

You need an Anthropic API key and a Supabase project (`SUPABASE_URL`,
`SUPABASE_SECRET_KEY`) for paper storage and mapping cache.

**Docker Compose (single VM)**

Install Docker Engine with the Compose plugin on a Linux VM. The stack runs the
frontend/reverse proxy, FastAPI server, Celery worker, and Redis on that VM and
publishes only one port. Anthropic and Supabase remain external managed
services, so their credentials are required.

```bash
# Edit .env: ANTHROPIC_API_KEY, SUPABASE_URL, and SUPABASE_SECRET_KEY
docker compose up --build -d
docker compose ps
```

Open `http://VM_IP:8080`. API requests use the same public origin under
`/api`, while the API and Redis ports remain private to the VM's Docker
network. To use another public port, change `APP_PORT` in `.env`; also allow
that TCP port in the VM firewall/security group.

Useful operations:

```bash
docker compose logs -f
docker compose restart
git pull && docker compose up --build -d
docker compose down
```

User-study interaction logs (JSONL under `STUDY_LOG_DIR`) are written by the
API container to a host directory, default `./study_logs` next to
`docker-compose.yml` (`STUDY_LOG_HOST_DIR` in `.env`). After participants use
the app, inspect or copy that folder on the VM; it is not removed by image
rebuilds.

`docker compose down` preserves the Redis and worker cache volumes. Add `-v`
only when you intentionally want to erase them. Apply the SQL migrations in
`supabase/migrations/` to the configured Supabase project before first use.

**Local development**

Requires [uv](https://docs.astral.sh/uv/), Node.js, and Redis on port 6379.

```bash
# Add Supabase keys; REDIS_URL defaults to redis://localhost:6379/0

cd backend && uv sync
cd ../frontend && npm install
cd .. && make up
```

UI at http://localhost:5173, API at http://localhost:8000. Use `make down`, `make status`, and `make logs` to manage processes.

For Cloud Run deployment, see `deploycommands.md`.
