# Project Memory

## Active Epics & Tasks
- (Add active high-level tasks or milestones here)

## Core Invariants & Architecture Rules
- (Add non-negotiable architecture decisions and constraints here)

## Domain Vocabulary & Gotchas
- `scripts/_pathutil.py` is the single shared helper for sys.path bootstrapping (exports `add_import_paths()`, `SCRIPT_DIR`, `ROOT_DIR`). All of scripts/init_all.py, migrate_to_pg.py, sync_meilisearch.py must use it via `sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from _pathutil import ...` — do not re-inline the candidate-path loop.
- Root `pyproject.toml` intentionally keeps `redis` (needed transitively: scripts/init_all.py imports backend/wait_for_services.py which does `import redis`) but must NOT carry `jinja2` (only backend/pyproject.toml needs it, for fastapi-cache2's coder — backend has its own separate venv/lockfile, see backend/README.md's `uv run uvicorn` workflow run from backend/).
- `backend/entrypoint.sh` must keep the `if [ "$#" -gt 0 ]; then exec "$@"; fi` guard near the top — without it, the docker-compose/docker-stack `init` service's `command: ["python", "scripts/init_all.py"]` override is silently discarded and the container falls through to wait_for_services.py + uvicorn instead, so migration/sync never runs. Fixed 2026-08-17; don't regress this when touching entrypoint.sh again.
- `scripts/sync_meilisearch.py`'s Course query used `joinedload(Course.slots)` (a collection) together with `.yield_per(chunk_size)` — SQLAlchemy raises `InvalidRequestError: Can't use yield_per with eager loaders that require uniquing or row buffering`. This means Meilisearch sync had **never actually completed** in any real deployment before 2026-08-17 (masked because entrypoint.sh was separately swallowing the init service's command — see the exec "$@" entry below — so this crash was never hit in practice). Fixed by using `selectinload(Course.slots).joinedload(CourseSlot.room)` instead (verified end-to-end via `docker compose up init`: 136,939 docs indexed).
- `backend/app/main.py` catches `meilisearch.errors.MeilisearchApiError` specifically (not bare `Exception`) around `create_index()` (checks `.code == "index_already_exists"`) and around search/facets calls (checks `.code == "index_not_found"`, raises HTTPException(503) instead of returning a fallback value) — this matters because fastapi-cache2 only caches a successful return, so raising (not returning `{}`) avoids caching a stale "index not ready" state for up to an hour.
- The GitHub repo moved from `fusuyfusuy/boun-archive` to `fusuycorp/boun-archive` (org rename/transfer, discovered 2026-08-17 via a "repository moved" notice on push). Local `origin` remote was updated to `git@github.com:fusuycorp/boun-archive.git` — if a fresh clone or another machine still points at `fusuyfusuy/...`, update it the same way rather than relying on GitHub's redirect.
- `frontend/src/app.html` loads Umami analytics site-wide via a `<script defer src="https://umami.bogazici.app/script.js" data-website-id="f58e2223-ae5b-4963-9663-2bb7d0da6cb3">` tag in `<head>`, placed before `%sveltekit.head%`. Keep this when touching app.html.
- `scripts/sync_from_scraper.py` is the designated live ingestion script for `boun-scrape` feeds. Never use `scripts/migrate_to_pg.py` for live sync (it executes `Base.metadata.drop_all(engine)`). Course matching in `sync_from_scraper.py` and `backend/app/sync.py` is done via the composite unique key `(term_id, course_code, section)` matching `uq_courses_term_code_section`.
- Campus topography: `JF` (John Freely Hall) is located on **Güney Kampüs** (South Campus), whereas `EF` (Faculty of Education / Eğitim Fakültesi) is on **Kuzey Kampüs** (North Campus). Do not swap them when mapping rooms or calculating inter-campus commute constraints.
- `bountools.com` is the live public domain for the platform (`https://bountools.com`). Keep `bountools.com` as canonical in public environment variable templates and routing examples.
- Public documentation hygiene: Never leak private infrastructure node names (`tanri`, `worky`), internal orchestration IDs (`FnoW3VW_TLpX8sXKPL60v`), or local user paths (`/home/devhax/...`, `fusuyfusuy`) in public-facing markdown documents.
- [@scope: backend/app/main.py,backend/app/sync.py] POST /v1/webhooks/scraper is fail-closed: WEBHOOK_SECRET must be set unless ALLOW_INSECURE_WEBHOOK=1 in non-prod dev; VoID/DCAT base URLs bind strictly to PUBLIC_BASE_URL (never request.base_url).
- [@scope: backend/app/sync.py,scripts/sync_from_scraper.py] boun-scrape feeds use compound (after_timestamp, after_id) keyset cursors (ts|id, order=asc) and ROOM_CHANGED emits structured slots alongside rooms; slot room forward-fill is strictly scoped to contiguous hours within the same (day_code, normalized slot_title) block excluding TBA.
- [@scope: frontend/src/lib/schemas/planner.ts,frontend/src/routes/calendar/+page.svelte] GET /v1/courses/{id} returns relational instructor objects ({id, full_name}) and nullable slot fields; normalize at planner boundary (CoursePlannerItemSchema + normalizePlannerCourse) so localStorage schedules never wipe on reload or emit [object Object] in iCal.


## KNOWN DEBT (open only — one line per item, delete when done)
<!-- Deliberate gaps: - accepted <what> <- <why> -> <trigger> -->

- static OFFICIAL_TERM_BOUNDS table <- exact dates end at 2026-2027-3 -> update annually from academiccalendar.bogazici.edu.tr or scrape into terms table before Fall 2027
- in-memory instructor fold scan <- <=20k instructors (~2.6k today) -> add indexed search_name column if instructors > 20k
- client-side courses-only term filter <- /v1/departments/{dept}/instructors omits terms[] -> add terms[] or ?term= on backend if instructors tab needs term filtering
- career-wide preferred_slots <- /v1/analytics/instructor/{id}/legacy aggregates slots across all terms -> add ?term= support on backend if term-scoped slot histograms are needed
