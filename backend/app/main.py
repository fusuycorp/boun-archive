import asyncio
import hashlib
import json
import logging
import os
import re
import threading
import time
import urllib.parse
from collections import OrderedDict, deque
from collections.abc import Callable
from contextlib import asynccontextmanager, contextmanager, suppress
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
import meilisearch
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from fastapi_cache import FastAPICache
from fastapi_cache.backends.redis import RedisBackend
from fastapi_cache.coder import JsonCoder
from fastapi_cache.decorator import cache
from meilisearch.errors import MeilisearchApiError
from redis import asyncio as aioredis
from sqlalchemy import func, or_, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, defer, joinedload, selectinload

from . import database, models, schemas
from .analytics import MacroEngine
from .optimizer import (
    fetch_course_sections,
    prepare_requested_course_codes,
    solve_schedule_from_sections,
)
from .semantic import (
    course_history_to_json_ld,
    course_history_to_turtle,
    departments_to_json_ld,
    departments_to_turtle,
    generate_course_schedule_ics,
    generate_dcat_catalog_jsonld,
    generate_void_description,
    instructor_to_json_ld,
    instructor_to_turtle,
    resolve_current_term_id,
    resolve_term_date_range,
)
from .sync import (
    apply_deltas_batch,
    ensure_schema_columns,
    fold_turkish_ascii,
    normalize_code,
    normalize_code_compact,
    normalize_section,
    record_scrape_summary,
    repair_desc_url_query,
    search_instructors_folded,
    verify_webhook_signature,
    wait_meili_tasks,
)

ALLOWED_SORTS = {"term", "course_code", "title", "instructor", "credits", "ects"}

logger = logging.getLogger(__name__)

def escape_meili_filter(s: str) -> str:
    return s.replace("\\", "\\\\").replace("'", "\\'")

def escape_sql_wildcards(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

class ResponseAwareJsonCoder(JsonCoder):
    """JSON coder that preserves Starlette Response/JSONResponse media types and headers across cache hits."""

    @classmethod
    def encode(cls, value: Any) -> bytes:
        if isinstance(value, Response):
            body_text = (
                value.body.decode("utf-8")
                if isinstance(value.body, (bytes, bytearray))
                else str(value.body)
            )
            headers = {
                k.decode("latin-1"): v.decode("latin-1")
                for k, v in getattr(value, "raw_headers", [])
                if k.decode("latin-1").lower() not in ("content-length", "content-type")
            }
            return json.dumps(
                {
                    "_cached_starlette_response": True,
                    "content": body_text,
                    "status_code": value.status_code,
                    "media_type": value.media_type,
                    "headers": headers,
                }
            ).encode("utf-8")
        return super().encode(value)

    @classmethod
    def decode(cls, value: bytes) -> Any:
        decoded = super().decode(value)
        if isinstance(decoded, dict):
            if decoded.get("_cached_starlette_response") is True:
                return Response(
                    content=decoded.get("content", ""),
                    status_code=decoded.get("status_code", 200),
                    media_type=decoded.get("media_type"),
                    headers=decoded.get("headers") or {},
                )
            if (
                "status_code" in decoded
                and "media_type" in decoded
                and "body" in decoded
                and "raw_headers" in decoded
            ):
                headers = {
                    k: v
                    for k, v in decoded.get("raw_headers", [])
                    if isinstance(k, str)
                    and k.lower() not in ("content-length", "content-type")
                }
                return Response(
                    content=decoded.get("body", ""),
                    status_code=decoded.get("status_code", 200),
                    media_type=decoded.get("media_type"),
                    headers=headers,
                )
        return decoded


def custom_key_builder(
    func,
    namespace: str = "",
    *,
    request = None,
    response = None,
    args,
    kwargs,
) -> str:
    # Filter out Session/db/Request objects to prevent unique DB connection representation causing cache misses
    filtered_args = tuple(arg for arg in args if not isinstance(arg, (Session, Request)))
    filtered_kwargs = {
        k: v for k, v in kwargs.items()
        if not isinstance(v, (Session, Request)) and k not in ("db", "request")
    }
    accept_raw = (request.headers.get("accept", "") if request and hasattr(request, "headers") else "").lower()
    if "text/turtle" in accept_raw or "application/x-turtle" in accept_raw:
        accept_hdr = "text/turtle"
    elif "application/ld+json" in accept_raw or "application/json-ld" in accept_raw:
        accept_hdr = "application/ld+json"
    else:
        accept_hdr = "application/json"
    cache_key = hashlib.md5(
        f"{func.__module__}:{func.__name__}:{filtered_args}:{filtered_kwargs}:{accept_hdr}".encode()
    ).hexdigest()
    return f"{namespace}:v3:{cache_key}"

_MEILI_BOOT_ADVISORY_LOCK_ID = 4288193


def _acquire_meili_boot_lock() -> tuple[Any | None, bool]:
    """Acquire an exclusive PostgreSQL advisory lock so only one worker boots Meilisearch."""
    try:
        if database.engine.dialect.name != "postgresql":
            return None, True
        conn = database.engine.connect()
        acquired = bool(
            conn.execute(
                text("SELECT pg_try_advisory_lock(:lock_id)"),
                {"lock_id": _MEILI_BOOT_ADVISORY_LOCK_ID},
            ).scalar()
        )
        if not acquired:
            conn.close()
            return None, False
        return conn, True
    except Exception as exc:
        logger.warning("Meilisearch boot lock check skipped (%s); proceeding.", exc)
        return None, True


def _release_meili_boot_lock(lock_conn: Any | None) -> None:
    if lock_conn is None:
        return
    try:
        lock_conn.execute(
            text("SELECT pg_advisory_unlock(:lock_id)"),
            {"lock_id": _MEILI_BOOT_ADVISORY_LOCK_ID},
        )
    except Exception:
        pass
    finally:
        lock_conn.close()


def _run_initial_meili_sync_with_lock(lock_conn: Any | None) -> None:
    try:
        from scripts.sync_meilisearch import sync_meilisearch

        sync_meilisearch(force=True)
    except Exception as sync_err:
        logger.warning("Initial Meilisearch sync failed: %s", sync_err)
    finally:
        _release_meili_boot_lock(lock_conn)


def _trigger_initial_meili_sync_if_empty(lock_conn: Any | None = None) -> bool:
    """Spawn background Meilisearch sync if index is empty; returns True if thread owns lock_conn."""
    try:
        stats = MEILI_CLIENT.index("courses").get_stats()
        doc_count = getattr(stats, "number_of_documents", None)
        if doc_count is None and isinstance(stats, dict):
            doc_count = stats.get("numberOfDocuments", 0)
        if doc_count != 0:
            return False
        logger.info("Meilisearch 'courses' index has 0 documents. Triggering background sync from PostgreSQL...")
        import sys
        from pathlib import Path

        root_path = str(Path(__file__).resolve().parent.parent)
        if root_path not in sys.path:
            sys.path.insert(0, root_path)
        threading.Thread(
            target=_run_initial_meili_sync_with_lock,
            args=(lock_conn,),
            daemon=True,
        ).start()
        return True
    except Exception as e:
        logger.warning("Meilisearch stats check failed on startup: %s", e)
        return False


def _configure_meili_boot_index() -> None:
    try:
        create_task = MEILI_CLIENT.create_index("courses", {"primaryKey": "id"})
        wait_meili_tasks(MEILI_CLIENT, [create_task], timeout_in_ms=30000)
    except MeilisearchApiError as e:
        if e.code != "index_already_exists":
            logger.error("Failed to create Meilisearch 'courses' index: %s", e)
    except RuntimeError as e:
        if "index_already_exists" not in str(e):
            logger.error("Failed to create Meilisearch 'courses' index: %s", e)

    settings_task = MEILI_CLIENT.index("courses").update_settings(
        {
            "filterableAttributes": [
                "term",
                "dept_code",
                "department",
                "instructor",
                "instructor_id",
                "delivery_method",
                "has_syllabus",
            ],
            "searchableAttributes": [
                "course_code",
                "title",
                "instructor",
                "department",
                "catalog_text",
                "syllabus_snippet",
            ],
            "faceting": {"maxValuesPerFacet": 10000},
            "pagination": {"maxTotalHits": 200000},
            "sortableAttributes": ["term", "course_code", "title", "instructor", "credits", "ects"],
        }
    )
    wait_meili_tasks(MEILI_CLIENT, [settings_task], timeout_in_ms=30000)


def _init_meilisearch_on_boot() -> None:
    if not MEILI_MASTER_KEY:
        logger.warning("MEILI_MASTER_KEY is unset; skipping Meilisearch boot initialization.")
        return
    lock_conn, acquired = _acquire_meili_boot_lock()
    if not acquired:
        logger.info("Another worker holds Meilisearch boot lock; skipping duplicate boot init.")
        return
    lock_transferred = False
    try:
        _configure_meili_boot_index()
        lock_transferred = _trigger_initial_meili_sync_if_empty(lock_conn)
    except Exception as e:
        logger.warning("Meilisearch setup/configuration encountered an issue on startup: %s", e)
    finally:
        if not lock_transferred:
            _release_meili_boot_lock(lock_conn)


def _check_startup_schema() -> None:
    dialect_name = getattr(getattr(database.engine, "dialect", None), "name", None)
    if dialect_name == "postgresql":
        if not sa_inspect(database.engine).has_table("alembic_version"):
            logger.warning(
                "PostgreSQL alembic_version table missing on startup; skipping runtime DDL (init_all.py owns schema)."
            )
        return
    ensure_schema_columns(database.engine)


@asynccontextmanager
async def lifespan(app: FastAPI):
    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379")
    redis = aioredis.from_url(redis_url, socket_timeout=5, socket_connect_timeout=5)
    app.state.redis = redis
    FastAPICache.init(
        RedisBackend(redis),
        prefix="fastapi-cache",
        coder=ResponseAwareJsonCoder,
        key_builder=custom_key_builder,
    )

    try:
        await asyncio.to_thread(_check_startup_schema)
    except Exception as e:
        logger.warning("Schema check skipped on startup: %s", e)

    await asyncio.to_thread(_init_meilisearch_on_boot)

    # Start background scraper sync on boot only if explicitly enabled (sync_worker handles daemon sync in cluster)
    if os.getenv("ENABLE_BOOT_SYNC", "").lower() in ("true", "1", "yes"):
        threading.Thread(target=_run_scraper_sync_job, kwargs={"mode": "incremental"}, daemon=True).start()

    try:
        yield
    finally:
        app.state.redis = None
        if hasattr(redis, "aclose"):
            await redis.aclose()
        elif hasattr(redis, "close"):
            await redis.close()

def _run_scraper_sync_job(term_id: str | None = None, mode: str = "incremental") -> None:
    """Helper executed in background thread to sync from scraper and update DB + Meilisearch."""
    import subprocess
    import sys
    from pathlib import Path
    
    app_dir = Path(__file__).resolve().parent.parent
    candidates = [
        app_dir / "scripts" / "sync_from_scraper.py",
        app_dir.parent / "scripts" / "sync_from_scraper.py",
        Path("/app/scripts/sync_from_scraper.py")
    ]
    script_path = next((str(p) for p in candidates if p.exists()), None)
    if not script_path:
        logger.warning("Could not locate scripts/sync_from_scraper.py in candidate paths.")
        return

    working_dir = str(Path(script_path).parent.parent)
    cmd = [sys.executable, script_path, "--mode", mode]
    if term_id:
        cmd.extend(["--term", term_id])
    try:
        logger.info("Executing background scraper sync: %s", " ".join(cmd))
        proc = subprocess.run(cmd, cwd=working_dir, capture_output=True, text=True, timeout=600)
        if proc.returncode == 0:
            logger.info("Background scraper sync completed successfully.")
        else:
            logger.warning("Background scraper sync finished with code %d: %s", proc.returncode, proc.stderr[:300])
    except Exception as e:
        logger.error("Background scraper sync execution failed: %s", e)

def _resolve_environment() -> str:
    return os.getenv("ENVIRONMENT", "development").strip().lower() or "development"


def _resolve_cors_origins(environment: str, raw_cors: str | None, public_base_url: str) -> list[str]:
    origins = [origin.strip() for origin in (raw_cors or "").split(",") if origin.strip()]
    if environment == "production":
        filtered = [o for o in origins if o != "*"]
        if "*" in origins:
            logger.warning("Wildcard '*' CORS_ORIGINS disallowed in production; using explicit origin.")
        return filtered or [public_base_url]
    return origins or ["*"]


def _resolve_meili_master_key(environment: str, raw_key: str | None) -> str:
    clean = (raw_key or "").strip()
    if clean:
        return clean
    if environment == "production":
        raise RuntimeError("MEILI_MASTER_KEY must be set when ENVIRONMENT=production.")
    return "boun_meili_master_key"


ENVIRONMENT = _resolve_environment()
IS_PRODUCTION = ENVIRONMENT == "production"
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "https://bountools.com").strip().rstrip("/") or "https://bountools.com"

app = FastAPI(
    title="BOUN Archive API",
    description="Open Data & Semantic Linked Data API for Boğaziçi University's academic catalog, course history, schedules, and quota analytics.",
    version="1.0.0",
    docs_url=None if IS_PRODUCTION else "/docs",
    redoc_url=None if IS_PRODUCTION else "/redoc",
    openapi_url=None if IS_PRODUCTION else "/openapi.json",
    lifespan=lifespan,
)

# Middlewares
app.add_middleware(GZipMiddleware, minimum_size=1000)

cors_origins = _resolve_cors_origins(ENVIRONMENT, os.getenv("CORS_ORIGINS"), PUBLIC_BASE_URL)
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "HEAD", "OPTIONS"],
    allow_headers=["*"],
)

# Meilisearch Client
MEILI_MASTER_KEY = _resolve_meili_master_key(ENVIRONMENT, os.getenv("MEILI_MASTER_KEY"))

MEILI_CLIENT = meilisearch.Client(
    os.getenv("MEILI_URL", "http://localhost:7700"),
    MEILI_MASTER_KEY,
    timeout=5,
)

_MAX_WEBHOOK_BODY_BYTES = 2 * 1024 * 1024

_DB_SORT_COLUMN_MAP = {
    "course_code": models.Course.course_code,
    "title": models.Course.title,
    "credits": models.Course.credits,
    "ects": models.Course.ects,
    "term": models.Course.term_id,
}


def _get_global_facets_from_db(db: Session) -> dict:
    try:
        term_counts = dict(
            db.query(models.Course.term_id, func.count(models.Course.id))
            .group_by(models.Course.term_id)
            .all()
        )
        dept_counts = dict(
            db.query(models.Course.dept_kisaadi, func.count(models.Course.id))
            .group_by(models.Course.dept_kisaadi)
            .all()
        )
        delivery_counts = dict(
            db.query(models.Course.delivery_method, func.count(models.Course.id))
            .filter(models.Course.delivery_method.isnot(None))
            .group_by(models.Course.delivery_method)
            .all()
        )
        syllabus_rows = (
            db.query(models.Course.has_syllabus, func.count(models.Course.id))
            .group_by(models.Course.has_syllabus)
            .all()
        )
        has_syllabus_counts: dict[str, int] = {}
        for flag, count in syllabus_rows:
            key = "true" if flag else "false"
            has_syllabus_counts[key] = has_syllabus_counts.get(key, 0) + count
        instructor_counts = dict(
            db.query(models.Instructor.full_name, func.count(models.Course.id))
            .join(models.Course, models.Course.instructor_id == models.Instructor.id)
            .group_by(models.Instructor.full_name)
            .all()
        )
        return {
            "term": term_counts,
            "dept_code": dept_counts,
            "instructor": instructor_counts,
            "delivery_method": delivery_counts,
            "has_syllabus": has_syllabus_counts,
        }
    except Exception as e:
        logger.error("DB facet fallback error: %s", e)
        raise HTTPException(status_code=503, detail="Database facet service temporarily unavailable")


def _apply_db_search_query_filter(query: Any, q: str, db: Session | None = None) -> tuple[Any, bool]:
    if not q or not q.strip():
        return query, False
    clean_q = escape_sql_wildcards(q.strip())
    clean_q_nospace = clean_q.replace(" ", "")
    pattern = f"%{clean_q}%"
    pattern_nospace = f"%{clean_q_nospace}%"
    query = (
        query.outerjoin(models.Instructor)
        .outerjoin(models.Department)
        .outerjoin(
            models.CourseCatalog,
            func.upper(func.replace(models.CourseCatalog.course_code, " ", ""))
            == func.upper(func.replace(models.Course.course_code, " ", "")),
        )
    )
    predicates: list[Any] = [
        models.Course.course_code.ilike(pattern, escape="\\"),
        func.replace(models.Course.course_code, " ", "").ilike(pattern_nospace, escape="\\"),
        models.Course.title.ilike(pattern, escape="\\"),
        models.Course.dept_kisaadi.ilike(pattern, escape="\\"),
        func.replace(models.Course.dept_kisaadi, " ", "").ilike(pattern_nospace, escape="\\"),
        models.Instructor.full_name.ilike(pattern, escape="\\"),
        models.Department.bolum.ilike(pattern, escape="\\"),
        models.Course.syllabus_text.ilike(pattern, escape="\\"),
        models.CourseCatalog.canonical_text.ilike(pattern, escape="\\"),
    ]
    if db is not None:
        matched_inst_ids = [
            inst_id for inst_id, _ in search_instructors_folded(db, q, word_prefix=True, max_results=200)
        ]
        if matched_inst_ids:
            predicates.append(models.Course.instructor_id.in_(matched_inst_ids))
    query = query.filter(or_(*predicates))
    return query, True


def _resolve_instructor_ids(db: Session, instructor_query: str) -> list[int]:
    target_fold = fold_turkish_ascii(instructor_query)
    if not target_fold:
        return []
    return [
        inst_id
        for inst_id, full_name in db.query(models.Instructor.id, models.Instructor.full_name).all()
        if full_name and fold_turkish_ascii(full_name) == target_fold
    ]


def _apply_db_instructor_filter(
    query: Any,
    instructor: str | None,
    has_instructor_join: bool,
    db: Session | None,
) -> tuple[Any, bool]:
    clean_inst = (instructor or "").strip()
    if not clean_inst:
        return query, has_instructor_join
    if fold_turkish_ascii(clean_inst) == "tba":
        return query.filter(models.Course.instructor_id.is_(None)), has_instructor_join
    if db is not None:
        matched_ids = _resolve_instructor_ids(db, clean_inst)
        if matched_ids:
            return query.filter(models.Course.instructor_id.in_(matched_ids)), has_instructor_join
        return query.filter(models.Course.instructor_id == -1), has_instructor_join
    if not has_instructor_join:
        query = query.join(models.Instructor)
        has_instructor_join = True
    return query.filter(func.upper(models.Instructor.full_name) == clean_inst.upper()), has_instructor_join


def _apply_db_search_filters(
    query: Any,
    term: list[str] | None,
    dept: list[str] | None,
    instructor: str | None,
    has_syllabus: bool | None,
    has_instructor_join: bool,
    db: Session | None = None,
) -> tuple[Any, bool]:
    if term:
        clean_terms = [t.strip() for t in term if t and t.strip()]
        if clean_terms:
            query = query.filter(models.Course.term_id.in_(clean_terms))
    if dept:
        clean_depts = [d.strip().upper() for d in dept if d and d.strip()]
        if clean_depts:
            query = query.filter(models.Course.dept_kisaadi.in_(clean_depts))
    query, has_instructor_join = _apply_db_instructor_filter(query, instructor, has_instructor_join, db)
    if has_syllabus is not None:
        query = query.filter(models.Course.has_syllabus.is_(has_syllabus))
    return query, has_instructor_join


def _apply_db_search_sorting(query: Any, sort_by: str | None, sort_order: str, has_instructor_join: bool) -> Any:
    if not sort_by:
        return query.order_by(models.Course.term_id.desc(), models.Course.course_code.asc())
    if sort_by == "instructor":
        if not has_instructor_join:
            query = query.outerjoin(models.Instructor)
        order_col = models.Instructor.full_name
    else:
        order_col = _DB_SORT_COLUMN_MAP.get(sort_by, models.Course.term_id)
    primary = order_col.desc() if sort_order == "desc" else order_col.asc()
    return query.order_by(primary, models.Course.course_code.asc())


def _serialize_db_search_hit(c: models.Course) -> dict:
    ordered_slots = sorted(
        c.slots,
        key=lambda s: (getattr(s, "slot_order", 0) or 0, getattr(s, "id", 0) or 0),
    )
    return {
        "id": c.id,
        "course_code": c.course_code,
        "title": c.title,
        "section": c.section,
        "term": c.term_id,
        "department": c.department.bolum if c.department else None,
        "dept_code": c.dept_kisaadi,
        "instructor": c.instructor.full_name if c.instructor else "TBA",
        "instructor_id": c.instructor_id,
        "credits": c.credits,
        "ects": c.ects,
        "delivery_method": c.delivery_method,
        "has_syllabus": bool(c.has_syllabus),
        "slots": [
            {
                "day_code": s.day_code,
                "slot_hour": s.slot_hour,
                "slot_title": s.slot_title,
                "session_type": getattr(s, "session_type", None) or "class",
                "slot_order": getattr(s, "slot_order", idx) if getattr(s, "slot_order", None) is not None else idx,
                "room": s.room.name if s.room else None,
                "room_name": s.room.name if s.room else None,
            }
            for idx, s in enumerate(ordered_slots)
        ],
    }


def _search_courses_from_db(
    db: Session,
    q: str,
    term: list[str] | None,
    dept: list[str] | None,
    instructor: str | None,
    sort_by: str | None,
    sort_order: str,
    limit: int,
    offset: int,
    has_syllabus: bool | None = None,
) -> dict:
    try:
        query = db.query(models.Course).options(
            defer(models.Course.syllabus_text),
            joinedload(models.Course.department),
            joinedload(models.Course.instructor),
            selectinload(models.Course.slots).joinedload(models.CourseSlot.room),
        )
        query, has_instructor_join = _apply_db_search_query_filter(query, q, db=db)
        query, has_instructor_join = _apply_db_search_filters(
            query, term, dept, instructor, has_syllabus, has_instructor_join, db=db
        )
        total_hits = query.count()
        query = _apply_db_search_sorting(query, sort_by, sort_order, has_instructor_join)
        courses = query.offset(offset).limit(limit).all()

        return {
            "hits": [_serialize_db_search_hit(c) for c in courses],
            "offset": offset,
            "limit": limit,
            "estimatedTotalHits": total_hits,
            "totalHits": total_hits,
            "facetDistribution": _get_global_facets_from_db(db),
        }
    except Exception as e:
        logger.error("DB search fallback error: %s", e)
        raise HTTPException(status_code=503, detail="Search fallback service temporarily unavailable")

@app.get("/")
def read_root():
    return {"message": "Welcome to the BOUN Archive API"}

@app.get("/health")
@app.head("/health")
def health_check():
    return {"status": "healthy"}

def _strip_keyset_cursor_ts(cursor_val: str | None) -> str | None:
    if not cursor_val:
        return None
    ts_part = cursor_val.split("|", 1)[0].strip()
    return ts_part or None


def _resolve_fallback_scrape_ts(db: Session, feed_map: dict[str, dict[str, Any]]) -> str | None:
    candidates: list[str] = []
    for feed_name in ("deltas", "quota_snapshots"):
        cursor_val = _strip_keyset_cursor_ts((feed_map.get(feed_name) or {}).get("last_cursor"))
        if cursor_val:
            candidates.append(cursor_val)
    for scalar in (
        db.query(func.max(models.CourseChange.timestamp)).scalar(),
        db.query(func.max(models.QuotaSnapshot.captured_at)).scalar(),
    ):
        if scalar:
            candidates.append(scalar)
    return max(candidates) if candidates else None


def _is_timestamp_stale(ts_str: str | None) -> bool:
    clean_ts = _strip_keyset_cursor_ts(ts_str)
    if not clean_ts:
        return True
    try:
        ts_dt = datetime.fromisoformat(clean_ts.replace("Z", "+00:00"))
        if ts_dt.tzinfo is None:
            ts_dt = ts_dt.replace(tzinfo=UTC)
        return (datetime.now(UTC) - ts_dt).total_seconds() / 3600 > 24
    except Exception:
        return True


_DEGRADED_RUN_STATUSES = frozenset({"failed", "partial", "cancelled"})


def _parse_upstream_run_meta(raw_cursor: str | None) -> dict[str, Any] | None:
    if not raw_cursor:
        return None
    try:
        parsed = json.loads(raw_cursor)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


@app.get("/v1/system/status", response_model=schemas.SystemStatusResponse)
@app.get("/v1/sync/status", response_model=schemas.SystemStatusResponse)
@cache(expire=30)
def get_system_status(db: Session = Depends(database.get_db)):
    sync_states = db.query(models.SyncState).all()
    feed_map: dict[str, dict[str, Any]] = {}
    upstream_scrape_ts: str | None = None
    local_sync_ts: str | None = None

    for s in sync_states:
        updated_iso = s.updated_at.isoformat() if s.updated_at else None
        feed_map[s.feed_name] = {"last_cursor": s.last_cursor, "updated_at": updated_iso}
        if s.feed_name == "upstream_run" and s.last_cursor:
            upstream_scrape_ts = s.last_cursor
        elif s.feed_name in ("local_sync", "scraper"):
            local_sync_ts = s.last_cursor or updated_iso

    if not upstream_scrape_ts:
        upstream_scrape_ts = _resolve_fallback_scrape_ts(db, feed_map)

    upstream_run = _parse_upstream_run_meta((feed_map.get("upstream_run_meta") or {}).get("last_cursor"))
    upstream_status = str(upstream_run.get("status") or "").strip().lower() if upstream_run else ""
    ts_stale = _is_timestamp_stale(upstream_scrape_ts)

    if upstream_status in _DEGRADED_RUN_STATUSES:
        is_stale = True
        status = "degraded"
    elif ts_stale:
        is_stale = True
        status = "stale"
    else:
        is_stale = False
        status = "healthy"

    return {
        "status": status,
        "last_scraped_at": upstream_scrape_ts,
        "last_sync_at": local_sync_ts,
        "latest_scrape_time": upstream_scrape_ts,
        "upstream_scrape_time": upstream_scrape_ts,
        "last_sync_time": local_sync_ts,
        "is_stale": is_stale,
        "upstream_run": upstream_run,
        "feeds": feed_map,
    }

def _meili_or_clause(field: str, values: list[str], uppercase: bool = False) -> str | None:
    terms: list[str] = []
    for raw in values:
        cleaned = raw.strip() if raw else ""
        if not cleaned:
            continue
        val = cleaned.upper() if uppercase else cleaned
        terms.append(f"{field} = '{escape_meili_filter(val)}'")
    return f"({' OR '.join(terms)})" if terms else None


def _build_meili_filter(
    term: list[str] | None,
    dept: list[str] | None,
    instructor: str | None,
    has_syllabus: bool | None,
    instructor_ids: list[int] | None = None,
) -> str | None:
    filter_list: list[str] = []
    if term:
        clause = _meili_or_clause("term", term, uppercase=False)
        if clause:
            filter_list.append(clause)
    if dept:
        clause = _meili_or_clause("dept_code", dept, uppercase=True)
        if clause:
            filter_list.append(clause)
    clean_inst = (instructor or "").strip()
    if instructor_ids:
        id_terms = [f"instructor_id = {int(inst_id)}" for inst_id in instructor_ids]
        filter_list.append(f"({' OR '.join(id_terms)})")
    elif clean_inst:
        meili_inst = "TBA" if fold_turkish_ascii(clean_inst) == "tba" else clean_inst
        filter_list.append(f"instructor = '{escape_meili_filter(meili_inst)}'")
    if has_syllabus is not None:
        filter_list.append(f"has_syllabus = {'true' if has_syllabus else 'false'}")
    return " AND ".join(filter_list) if filter_list else None


def _build_meili_sort(sort_by: str | None, sort_order: str) -> list[str]:
    if not sort_by:
        return ["term:desc", "course_code:asc"]
    if sort_by not in ALLOWED_SORTS:
        raise HTTPException(status_code=422, detail=f"sort_by must be one of {sorted(ALLOWED_SORTS)}")
    return [f"{sort_by}:{sort_order}"]


_MEILI_EMPTY_CACHE: tuple[float, bool] = (0.0, False)
_MEILI_EMPTY_CACHE_TTL = 5.0


def _extract_meili_doc_count(stats: Any) -> int | None:
    doc_count = getattr(stats, "number_of_documents", None)
    if doc_count is None and isinstance(stats, dict):
        doc_count = stats.get("numberOfDocuments")
    if isinstance(doc_count, int) and not isinstance(doc_count, bool):
        return doc_count
    return None


def _is_meili_index_empty(index: Any) -> bool:
    global _MEILI_EMPTY_CACHE
    now = time.monotonic()
    cached_at, cached_empty = _MEILI_EMPTY_CACHE
    is_live_index = isinstance(index, meilisearch.index.Index) and getattr(index, "uid", None) == "courses"
    if is_live_index and (now - cached_at) < _MEILI_EMPTY_CACHE_TTL:
        return cached_empty
    try:
        doc_count = _extract_meili_doc_count(index.get_stats())
        is_empty = doc_count == 0
    except Exception:
        is_empty = False
    if is_live_index:
        _MEILI_EMPTY_CACHE = (now, is_empty)
    return is_empty


def _resolve_meili_instructor_ids(db: Session, instructor: str | None) -> list[int] | None:
    clean_inst = (instructor or "").strip()
    if not clean_inst or fold_turkish_ascii(clean_inst) == "tba":
        return None
    try:
        resolved = _resolve_instructor_ids(db, clean_inst)
        return resolved or None
    except SQLAlchemyError as exc:
        logger.warning("PG instructor lookup failed during Meilisearch search; falling back to name filter: %s", exc)
        return None


def _execute_search_courses(
    db: Session,
    q: str,
    term: list[str] | None,
    dept: list[str] | None,
    instructor: str | None,
    has_syllabus: bool | None,
    sort_by: str | None,
    sort_order: str,
    limit: int,
    offset: int,
) -> tuple[Any, bool]:
    clean_instructor = (instructor or "").strip() or None
    instructor_ids = _resolve_meili_instructor_ids(db, clean_instructor)
    meili_filter = _build_meili_filter(term, dept, clean_instructor, has_syllabus, instructor_ids=instructor_ids)
    sort_list = _build_meili_sort(sort_by, sort_order)

    try:
        index = MEILI_CLIENT.index("courses")
        result = index.search(
            q,
            {
                "filter": meili_filter,
                "limit": limit,
                "offset": offset,
                "facets": ["term", "dept_code", "instructor", "delivery_method", "has_syllabus"],
                "sort": sort_list,
            },
        )
        zero_hits = (
            (result.get("estimatedTotalHits", 0) or 0) == 0
            and (result.get("totalHits", 0) or 0) == 0
        )
        if zero_hits:
            unfiltered = not q.strip() and not meili_filter
            if unfiltered or _is_meili_index_empty(index):
                db_res = _search_courses_from_db(
                    db, q, term, dept, clean_instructor, sort_by, sort_order, limit, offset, has_syllabus=has_syllabus
                )
                if db_res.get("totalHits", 0) > 0:
                    logger.warning(
                        "Meilisearch index 'courses' returned 0 hits (index empty) while PG has %d; serving PG fallback",
                        db_res["totalHits"],
                    )
                    return JSONResponse(content=db_res, headers={"Cache-Control": "no-store"}), False
                if not unfiltered:
                    return JSONResponse(content=result, headers={"Cache-Control": "no-store"}), False
        return result, True
    except MeilisearchApiError as e:
        if e.code == "index_not_found":
            logger.warning("Meilisearch index 'courses' not ready during search; raising 503 to avoid caching empty state")
            raise HTTPException(status_code=503, detail="Search index is initializing")
        logger.warning("Meilisearch API error, falling back to PostgreSQL: %s", e)
        db_res = _search_courses_from_db(
            db, q, term, dept, clean_instructor, sort_by, sort_order, limit, offset, has_syllabus=has_syllabus
        )
        return JSONResponse(content=db_res, headers={"Cache-Control": "no-store"}), False
    except Exception as e:
        logger.warning("Meilisearch search error, falling back to PostgreSQL: %s", e)
        db_res = _search_courses_from_db(
            db, q, term, dept, clean_instructor, sort_by, sort_order, limit, offset, has_syllabus=has_syllabus
        )
        return JSONResponse(content=db_res, headers={"Cache-Control": "no-store"}), False


def _get_search_cache_context(request: Request | None) -> tuple[Any, Any, str] | None:
    if not FastAPICache.get_enable():
        return None
    if request is not None and request.headers.get("Cache-Control") == "no-store":
        return None
    try:
        return FastAPICache.get_backend(), FastAPICache.get_coder(), FastAPICache.get_prefix()
    except AssertionError:
        return None


@app.get("/v1/search")
async def search_courses(
    request: Request,
    response: Response,
    q: str = "",
    term: list[str] = Query(None),
    dept: list[str] = Query(None),
    instructor: str | None = None,
    has_syllabus: bool | None = Query(None),
    sort_by: str | None = Query(None),
    sort_order: Literal["asc", "desc"] = "asc",
    limit: int = Query(20, ge=0, le=500),
    offset: int = Query(0, ge=0, le=10_000),
    db: Session = Depends(database.get_db),
):
    expire = 600
    cache_ctx = _get_search_cache_context(request)
    cache_key: str | None = None
    if cache_ctx is not None:
        backend, coder, prefix = cache_ctx
        cache_key = custom_key_builder(
            search_courses,
            f"{prefix}:",
            request=request,
            response=response,
            args=(),
            kwargs={
                "q": q,
                "term": term,
                "dept": dept,
                "instructor": instructor,
                "has_syllabus": has_syllabus,
                "sort_by": sort_by,
                "sort_order": sort_order,
                "limit": limit,
                "offset": offset,
            },
        )
        if request.headers.get("Cache-Control") != "no-cache":
            try:
                ttl, cached = await backend.get_with_ttl(cache_key)
                if cached is not None:
                    response.headers.update(
                        {
                            "Cache-Control": f"max-age={ttl}",
                            FastAPICache.get_cache_status_header(): "HIT",
                        }
                    )
                    return coder.decode(cached)
            except Exception:
                logger.warning("Error retrieving search cache key '%s'", cache_key, exc_info=True)

    result, cacheable = await asyncio.to_thread(
        _execute_search_courses,
        db,
        q,
        term,
        dept,
        instructor,
        has_syllabus,
        sort_by,
        sort_order,
        limit,
        offset,
    )
    if cacheable and cache_ctx is not None and cache_key is not None:
        backend, coder, _ = cache_ctx
        try:
            encoded = coder.encode(result)
            await backend.set(cache_key, encoded, expire)
            response.headers.update(
                {
                    "Cache-Control": f"max-age={expire}",
                    FastAPICache.get_cache_status_header(): "MISS",
                }
            )
        except Exception:
            logger.warning("Error setting search cache key '%s'", cache_key, exc_info=True)
    return result

@app.get("/v1/facets")
@cache(expire=3600)
def get_global_facets(db: Session = Depends(database.get_db)):
    try:
        # Return facets for all documents (empty search)
        results = MEILI_CLIENT.index('courses').search("", {
            'facets': ['term', 'dept_code', 'delivery_method', 'has_syllabus'],
            'limit': 0
        })
        facet_dist = results.get('facetDistribution', {})
        if not facet_dist or not facet_dist.get('term'):
            facets_from_db = _get_global_facets_from_db(db)
            if not facets_from_db or not facets_from_db.get('term'):
                raise HTTPException(status_code=503, detail="Search facets temporarily unavailable")
            return facets_from_db
        return facet_dist
    except HTTPException:
        raise
    except Exception as e:
        logger.warning("Meilisearch facets error, falling back to PostgreSQL: %s", e)
        facets_from_db = _get_global_facets_from_db(db)
        if not facets_from_db or not facets_from_db.get('term'):
            raise HTTPException(status_code=503, detail="Search facets temporarily unavailable")
        return facets_from_db

# Canonical Building and Campus Topology for Boğaziçi University
# Invariant: JF (John Freely Hall) is in Güney, EF (Education Faculty) is in Kuzey, HH (Hamlin Hall) is in Güney
ROOM_LOCATION_REGISTRY = {
    # Kuzey Kampüs (North)
    "EF": ("Education Faculty", "Kuzey"),
    "NH": ("New Hall", "Kuzey"),
    "KB": ("Kare Blok", "Kuzey"),
    "KBPCLAB": ("Kare Blok PC Lab", "Kuzey"),
    "KBZ": ("Kare Blok Basement", "Kuzey"),
    "BM": ("Computer Engineering", "Kuzey"),
    "ETA": ("ETA Building", "Kuzey"),
    "ETAB": ("ETA Building Block B", "Kuzey"),
    "ETB": ("ETA Building Block B", "Kuzey"),
    "ET": ("ETA Building", "Kuzey"),
    "KP": ("Kuzey Park", "Kuzey"),
    "KPARK": ("Kuzey Park", "Kuzey"),
    "PARK": ("Kuzey Park", "Kuzey"),
    "PARK1": ("Kuzey Park", "Kuzey"),
    "PARK2": ("Kuzey Park", "Kuzey"),
    "VY": ("Vedat Yerlici", "Kuzey"),
    "VYKM": ("Vedat Yerlici Center", "Kuzey"),
    "VB": ("Vedat Yerlici", "Kuzey"),
    "KYD": ("Kuzey YADYOK", "Kuzey"),
    "SL": ("Student Labs", "Kuzey"),
    "BİM": ("Bilgi İşlem Merkezi", "Kuzey"),
    "BIM": ("Bilgi İşlem Merkezi", "Kuzey"),
    "KGYM": ("Kuzey Spor Salonu", "Kuzey"),

    # Güney Kampüs (South)
    "JF": ("John Freely Hall", "Güney"),
    "HH": ("Hamlin Hall", "Güney"),
    "HAMLİN": ("Hamlin Hall", "Güney"),
    "HAMLIN": ("Hamlin Hall", "Güney"),
    "TB": ("Basic Sciences (Anderson)", "Güney"),
    "TBA": ("Anderson Hall", "Güney"),
    "TBD": ("Basic Sciences Block D", "Güney"),
    "AND": ("Anderson Hall", "Güney"),
    "IB": ("Washburn Hall (İİBF)", "Güney"),
    "İB": ("Washburn Hall (İİBF)", "Güney"),
    "İBRAHİM": ("İbrahim Bodur Oditoryumu", "Güney"),
    "IBRAHIM": ("İbrahim Bodur Oditoryumu", "Güney"),
    "M": ("Engineering Building", "Güney"),
    "NB": ("Natuk Birkan", "Güney"),
    "NBB": ("Natuk Birkan Block B", "Güney"),
    "NBZ": ("Natuk Birkan Basement", "Güney"),
    "ALH": ("Albert Long Hall", "Güney"),
    "DODGE": ("Dodge Hall Gym", "Güney"),
    "DOGE": ("Dodge Hall Gym", "Güney"),
    "SOC": ("Sociology Seminar Rooms", "Güney"),
    "ATA": ("Atatürk Institute", "Güney"),
    "GYD": ("Güney YADYOK", "Güney"),
    "SC": ("Science Hall", "Güney"),
    "FED": ("Arts & Sciences", "Güney"),
    "ÖFB": ("Öğrenci Faaliyetleri Binası", "Güney"),
    "OFB": ("Öğrenci Faaliyetleri Binası", "Güney"),
    "ÖZGER": ("Özger Arnas Salonu", "Güney"),
    "OZGER": ("Özger Arnas Salonu", "Güney"),
    "HÜLYA": ("Hülya Sanat Atölyesi", "Güney"),
    "HULYA": ("Hülya Sanat Atölyesi", "Güney"),
    "REVİR": ("Güney Revir", "Güney"),
    "REVIR": ("Güney Revir", "Güney"),
    "GÜNEY": ("Güney Kampüs", "Güney"),
    "GUNEY": ("Güney Kampüs", "Güney"),

    # Hisar Kampüs
    "HKB": ("Hisar Campus Block B", "Hisar"),
    "HKC": ("Hisar Campus Block C", "Hisar"),
    "HKA": ("Hisar Campus Block A", "Hisar"),
    "HKD": ("Hisar Campus Block D", "Hisar"),
    "HB": ("Hisar Block B", "Hisar"),
    "HC": ("Hisar Block C", "Hisar"),
    "HA": ("Hisar Block A", "Hisar"),
    "HD": ("Hisar Block D", "Hisar"),
    "HİSAR": ("Hisar Campus", "Hisar"),
    "HISAR": ("Hisar Campus", "Hisar"),

    # Uçaksavar Kampüs
    "GKM": ("Garanti Culture Center", "Uçaksavar"),
    "AYHAN": ("Ayhan Şahenk Salonu", "Uçaksavar"),
    "UÇAKSAVAR": ("Uçaksavar Athletic Field", "Uçaksavar"),
    "UÇAKS": ("Uçaksavar Athletic Field", "Uçaksavar"),
    "PARKE": ("Uçaksavar Spor Salonu", "Uçaksavar"),

    # Kandilli Kampüs
    "KANDİLLİ": ("Kandilli Observatory", "Kandilli"),
    "KANDILLI": ("Kandilli Observatory", "Kandilli"),
    "KOERI": ("Kandilli Observatory", "Kandilli"),
    "BME": ("Biomedical Institute", "Kandilli"),
    "AZ": ("Aziz Sancar Binası (BME)", "Kandilli"),

    # Sarıtepe Kampüs (Kilyos)
    "KLY": ("Sarıtepe Prep Hall", "Kilyos"),
    "KİLYOS": ("Sarıtepe Campus", "Kilyos"),
    "KILYOS": ("Sarıtepe Campus", "Kilyos"),
    "YYD": ("Sarıtepe YADYOK", "Kilyos"),
}

_VIRTUAL_KEYWORDS = ("ONLINE", "UZAKTAN", "VIRTUAL", "WEB", "ZOOM")

_BUILDING_CAMPUS_RULES = (
    ("Kuzey", ("NEW HALL", "KARE", "EDUCATION", "EĞİTİM", "KUZEY", "COMPUTER", "ETA", "YERLICI", "BİM")),
    ("Güney", ("FREELY", "JOHN", "ANDERSON", "WASHBURN", "ENGINEERING", "NATUK", "HAMLIN", "GÜNEY", "SOUTH")),
    ("Hisar", ("HISAR", "HİSAR")),
    ("Uçaksavar", ("UÇAKSAVAR", "GARANTI", "ŞAHENK")),
    ("Kandilli", ("KANDİLLİ", "KANDILLI")),
    ("Kilyos", ("KİLYOS", "KILYOS", "SARITEPE")),
)

_PREFIX_CAMPUS_RULES = (
    ("Güney", "Hamlin Hall", ("HH", "HAML", "HÜL", "HUL"), ()),
    ("Hisar", "Hisar Building", ("HK", "HB", "HC", "HA", "HD", "HİS", "HIS"), ()),
    ("Kandilli", "Kandilli Building", ("BME", "KOERI", "KAND"), ()),
    ("Kilyos", "Sarıtepe Building", ("KLY", "KİL", "KIL"), ()),
    ("Kuzey", "Kuzey Building", ("EF", "NH", "BM", "ETA", "VY", "K"), ("BME", "KAND", "KOERI", "KLY", "KİL", "KIL")),
    ("Güney", "Güney Building", ("M", "T", "JF", "İB", "IB", "NB"), ("MBG",)),
)


def _infer_campus_from_building(b_clean: str) -> str:
    b_upper = b_clean.upper()
    for campus_name, keywords in _BUILDING_CAMPUS_RULES:
        if any(w in b_upper for w in keywords):
            return campus_name
    return "Other"


def _infer_campus_from_prefix(upper: str, clean: str) -> tuple[str, str] | None:
    for campus_name, label, prefixes, excluded in _PREFIX_CAMPUS_RULES:
        if excluded and upper.startswith(excluded):
            continue
        if upper.startswith(prefixes):
            return (f"{label} ({clean})", campus_name)
    return None


def resolve_room_location(room_name: str | None, building: str | None = None) -> tuple[str, str]:
    clean = (room_name or "").strip()
    b_clean = (building or "").strip()
    if not clean or clean.upper() in ("TBA", "N/A"):
        if b_clean:
            return (b_clean, _infer_campus_from_building(b_clean))
        return ("TBA" if clean.upper() == "TBA" else "Unassigned / Other", "Other")
    upper = clean.upper()
    if any(tag in upper for tag in _VIRTUAL_KEYWORDS):
        return ("Online / Remote", "Virtual")

    match = re.match(r"^([A-Za-zÇĞİÖŞÜçğıöşü]+)", clean)
    if match:
        prefix = match.group(1).upper()
        # Only match "TBA" to Anderson Hall when followed by room digits/block (e.g. "TBA 101"), never bare "TBA".
        if prefix != "TBA" or any(ch.isdigit() for ch in clean):
            reg = ROOM_LOCATION_REGISTRY.get(prefix)
            if reg:
                return (b_clean or reg[0], reg[1])

    if b_clean:
        return (b_clean, _infer_campus_from_building(b_clean))

    return _infer_campus_from_prefix(upper, clean) or (
        f"Building {match.group(1).upper()}" if match else "Unassigned / Other",
        "Other",
    )


def _is_assigned_room(room_name: str | None) -> bool:
    return bool(room_name and room_name.strip().upper() not in ("", "N/A", "TBA"))


def _resolve_existing_term_id(db: Session, term: str) -> str:
    if db.query(models.Course.id).filter(models.Course.term_id == term).first():
        return term
    if "-" in term and "/" not in term:
        parts = term.rsplit("-", 1)
        if len(parts) == 2 and "-" in parts[0]:
            slash_term = f"{parts[0].replace('-', '/')}-{parts[1]}"
            if db.query(models.Course.id).filter(models.Course.term_id == slash_term).first():
                return slash_term
    if "/" in term:
        dash_term = term.replace("/", "-")
        if db.query(models.Course.id).filter(models.Course.term_id == dash_term).first():
            return dash_term
    return term


def _build_ghost_schedule_payload(results: list[Any]) -> list[dict[str, Any]]:
    """Build lossless per-slot room occupancy items without fabricating rooms across hours/sessions."""
    payload: list[dict[str, Any]] = []
    for r in results:
        if not _is_assigned_room(r.room_name):
            continue
        bldg, cmp_name = resolve_room_location(r.room_name, r.building)
        payload.append(
            {
                "day_code": r.day_code,
                "slot_hour": r.slot_hour,
                "room_name": r.room_name,
                "building": bldg,
                "campus": cmp_name,
                "course_code": r.course_code,
                "section": r.section,
                "dept_kisaadi": r.dept_kisaadi,
                "session_type": r.session_type or "class",
                "slot_title": r.slot_title,
                "slot_order": r.slot_order if r.slot_order is not None else 0,
            }
        )
    return payload


def _filter_ghost_payload(
    payload: list[dict[str, Any]], building: list[str] | None, campus: list[str] | None
) -> list[dict[str, Any]]:
    if building:
        clean_b = {b.strip().lower() for b in building if b and b.strip()}
        payload = [item for item in payload if item["building"].lower() in clean_b]
    if campus:
        clean_c = {c.strip().lower() for c in campus if c and c.strip()}
        payload = [item for item in payload if item["campus"].lower() in clean_c]
    return payload


@app.get("/v1/analytics/ghost-schedule/{term:path}")
@cache(expire=3600)
def get_ghost_schedule(
    term: str,
    dept: list[str] = Query(None),
    building: list[str] = Query(None),
    campus: list[str] = Query(None),
    db: Session = Depends(database.get_db),
):
    target_term = _resolve_existing_term_id(db, term)
    query = (
        db.query(
            models.CourseSlot.course_id,
            models.CourseSlot.day_code,
            models.CourseSlot.slot_hour,
            models.CourseSlot.slot_title,
            models.CourseSlot.session_type,
            models.CourseSlot.slot_order,
            models.Room.name.label("room_name"),
            models.Room.building.label("building"),
            models.Course.course_code,
            models.Course.section,
            models.Course.dept_kisaadi,
        )
        .join(models.Course)
        .outerjoin(models.Room)
        .filter(models.Course.term_id == target_term)
        .order_by(models.CourseSlot.course_id, models.CourseSlot.slot_order, models.CourseSlot.id)
    )
    if dept:
        clean_depts = [d.strip().upper() for d in dept if d and d.strip()]
        query = query.filter(models.Course.dept_kisaadi.in_(clean_depts))

    payload = _build_ghost_schedule_payload(query.all())
    return _filter_ghost_payload(payload, building, campus)

# Macro Analytics Endpoints
@app.get("/v1/analytics/macro/departments-evolution")
@cache(expire=86400)
def get_dept_evolution(db: Session = Depends(database.get_db)):
    return MacroEngine.get_department_evolution(db)

@app.get("/v1/analytics/macro/scheduling-heatmap")
@cache(expire=86400)
def get_heatmap(decade: int | None = Query(None, ge=1000, le=9999), db: Session = Depends(database.get_db)):
    return MacroEngine.get_scheduling_heatmap(db, decade)

@app.get("/v1/courses/catalog/{course_code}", response_model=schemas.CourseCatalogResponse)
@cache(expire=3600)
def get_course_catalog(course_code: str, db: Session = Depends(database.get_db)):
    clean_code = " ".join(course_code.strip().split())
    if not clean_code:
        raise HTTPException(status_code=404, detail="Course catalog not found")

    entry = (
        db.query(models.CourseCatalog)
        .filter(models.CourseCatalog.course_code == clean_code.upper())
        .first()
    )
    if not entry:
        no_spaces = clean_code.replace(" ", "").upper()
        entry = (
            db.query(models.CourseCatalog)
            .filter(func.upper(func.replace(models.CourseCatalog.course_code, " ", "")) == no_spaces)
            .first()
        )
    if not entry:
        return schemas.CourseCatalogResponse(course_code=clean_code, found=False).model_dump()
    return schemas.CourseCatalogResponse(
        course_code=entry.course_code,
        found=True,
        title=entry.title,
        en_url=entry.en_url,
        tr_url=entry.tr_url,
        en_text=entry.en_text,
        tr_text=entry.tr_text,
        canonical_text=entry.canonical_text,
        updated_at=entry.updated_at,
    ).model_dump()


@app.get("/v1/courses/{course_id}/syllabus-text", response_model=schemas.CourseSyllabusResponse)
@cache(expire=3600)
def get_course_syllabus_text(course_id: int, db: Session = Depends(database.get_db)):
    course = db.query(models.Course).filter(models.Course.id == course_id).first()
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")
    return schemas.CourseSyllabusResponse(
        course_id=course.id,
        term_id=course.term_id,
        course_code=course.course_code,
        section=course.section,
        has_syllabus=bool(course.has_syllabus),
        syllabus_url=course.syllabus_url,
        desc_url=repair_desc_url_query(course.desc_url),
        syllabus_text=course.syllabus_text or "",
    ).model_dump()


@app.get("/v1/courses/{course_id}", response_model=schemas.Course)
@cache(expire=3600)
def get_course(course_id: int, db: Session = Depends(database.get_db)):
    course = db.query(models.Course).options(
        defer(models.Course.syllabus_text),
        joinedload(models.Course.instructor),
        joinedload(models.Course.slots).joinedload(models.CourseSlot.room)
    ).filter(models.Course.id == course_id).first()
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")
    return schemas.Course.model_validate(course).model_dump()

@app.get("/v1/instructors", response_model=list[schemas.Instructor])
@cache(expire=3600)
def get_instructors(
    q: str = "",
    limit: int = Query(50, ge=1, le=500),
    db: Session = Depends(database.get_db),
):
    if not q or not q.strip():
        return (
            db.query(models.Instructor)
            .order_by(models.Instructor.full_name.asc())
            .limit(limit)
            .all()
        )
    matches = search_instructors_folded(db, q)[:limit]
    return [{"id": inst_id, "full_name": full_name} for inst_id, full_name in matches]

@app.get("/v1/instructors/{instructor_id}")
@cache(expire=3600)
def get_instructor(instructor_id: int, request: Request = None, db: Session = Depends(database.get_db)):
    instructor = db.query(models.Instructor).filter(models.Instructor.id == instructor_id).first()
    if not instructor:
        raise HTTPException(status_code=404, detail="Instructor not found")
    if request:
        accept = request.headers.get("accept", "").lower()
        if "text/turtle" in accept or "application/x-turtle" in accept:
            return Response(
                content=instructor_to_turtle(instructor.id, instructor.full_name),
                media_type="text/turtle; charset=utf-8",
                headers={"Vary": "Accept"},
            )
        if "application/ld+json" in accept or "application/json-ld" in accept:
            return JSONResponse(
                content=instructor_to_json_ld(instructor.id, instructor.full_name),
                media_type="application/ld+json",
                headers={"Vary": "Accept"},
            )
    return JSONResponse(
        content=schemas.Instructor.model_validate(instructor).model_dump(),
        headers={"Vary": "Accept"},
    )

def _summarize_instructor_courses(rows: list[Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    summary: dict[str, dict[str, Any]] = {}
    history: list[dict[str, Any]] = []
    for term_id, course_code, section, title in rows:
        code = " ".join((course_code or "").split())
        sec = section.strip() if section else None
        history.append({"term": term_id, "course_code": code, "section": sec, "title": title})
        if not code:
            continue
        entry = summary.setdefault(
            code,
            {"course_code": code, "title": title or "", "sections": set(), "terms": set(), "latest_term": term_id or "", "count": 0},
        )
        if sec:
            entry["sections"].add(sec)
        if term_id:
            entry["terms"].add(term_id)
            if not entry["latest_term"] or term_id > entry["latest_term"]:
                entry["latest_term"] = term_id
                if title:
                    entry["title"] = title
        entry["count"] += 1

    unique_courses = [
        {
            "course_code": v["course_code"],
            "title": v["title"],
            "sections": sorted(v["sections"]),
            "terms_count": len(v["terms"]),
            "latest_term": v["latest_term"],
            "total_offerings": v["count"],
        }
        for v in sorted(summary.values(), key=lambda x: x["count"], reverse=True)
    ]
    history.sort(key=lambda x: (x["term"] or "", x["course_code"] or "", x["section"] or ""), reverse=True)
    return unique_courses, history


@app.get("/v1/analytics/instructor/{instructor_id}/legacy")
@cache(expire=3600)
def get_instructor_legacy(instructor_id: int, db: Session = Depends(database.get_db)):
    instructor = db.query(models.Instructor).filter(models.Instructor.id == instructor_id).first()
    if not instructor:
        raise HTTPException(status_code=404, detail="Instructor not found")
    
    # Calculate legacy metrics using SQL GROUP BY
    most_frequent_query = db.query(
        models.Course.course_code,
        func.count(models.Course.id).label("freq")
    ).filter(
        models.Course.instructor_id == instructor_id
    ).group_by(
        models.Course.course_code
    ).order_by(
        func.count(models.Course.id).desc()
    ).limit(5).all()
    most_frequent = {row.course_code: row.freq for row in most_frequent_query}

    preferred_slots_query = db.query(
        models.CourseSlot.day_code,
        models.CourseSlot.slot_hour,
        func.count(models.CourseSlot.id).label("freq")
    ).join(
        models.Course
    ).filter(
        models.Course.instructor_id == instructor_id,
        models.CourseSlot.day_code.isnot(None),
        models.CourseSlot.slot_hour.isnot(None)
    ).group_by(
        models.CourseSlot.day_code,
        models.CourseSlot.slot_hour
    ).order_by(
        func.count(models.CourseSlot.id).desc()
    ).limit(5).all()

    slots_count = [
        {"day": row.day_code, "hour": int(row.slot_hour), "frequency": row.freq}
        for row in preferred_slots_query
    ]

    course_rows = (
        db.query(
            models.Course.term_id,
            models.Course.course_code,
            models.Course.section,
            models.Course.title,
        )
        .filter(models.Course.instructor_id == instructor_id)
        .all()
    )
    total_semesters = len({r.term_id for r in course_rows})
    unique_courses, history = _summarize_instructor_courses(course_rows)

    return {
        "instructor_name": instructor.full_name,
        "total_semesters_taught": total_semesters,
        "total_courses_taught": len(course_rows),
        "most_frequent_courses": most_frequent,
        "preferred_slots": slots_count,
        "courses_summary": unique_courses,
        "history": history,
    }

@app.get("/v1/terms", response_model=list[schemas.Term])
@cache(expire=300)
def get_terms(db: Session = Depends(database.get_db)):
    terms = db.query(models.Term).order_by(models.Term.id.desc()).all()
    current_term_id = resolve_current_term_id([t.id for t in terms])
    slot_rows = (
        db.query(
            models.Course.term_id,
            func.count(models.CourseSlot.room_id).label("assigned_room_slots"),
        )
        .join(models.CourseSlot, models.CourseSlot.course_id == models.Course.id)
        .filter(
            models.CourseSlot.day_code.isnot(None),
            func.trim(models.CourseSlot.day_code) != "",
            models.CourseSlot.slot_hour.isnot(None),
        )
        .group_by(models.Course.term_id)
        .all()
    )
    slot_flags = {
        row.term_id: (True, bool(row.assigned_room_slots and row.assigned_room_slots > 0))
        for row in slot_rows
    }
    payload = []
    for t in terms:
        item = schemas.Term.model_validate(t).model_dump()
        bounds = resolve_term_date_range(t.id)
        if bounds is not None:
            item["start_date"] = bounds[0].isoformat()
            item["end_date"] = bounds[1].isoformat()
        item["is_current"] = t.id == current_term_id
        has_slots, has_rooms = slot_flags.get(t.id, (False, False))
        item["has_schedule_slots"] = has_slots
        item["has_assigned_rooms"] = has_rooms
        payload.append(item)
    return payload

@app.get("/v1/departments")
@cache(expire=300)
def get_departments(request: Request = None, db: Session = Depends(database.get_db)):
    depts = db.query(models.Department).order_by(models.Department.kisaadi).all()
    valid_depts = [d for d in depts if d.kisaadi and not any(ch.isdigit() for ch in d.kisaadi)]
    dept_dicts = [schemas.Department.model_validate(d).model_dump() for d in valid_depts]
    if request:
        accept = request.headers.get("accept", "").lower()
        if "text/turtle" in accept or "application/x-turtle" in accept:
            return Response(
                content=departments_to_turtle(dept_dicts),
                media_type="text/turtle; charset=utf-8",
                headers={"Vary": "Accept"},
            )
        if "application/ld+json" in accept or "application/json-ld" in accept:
            return JSONResponse(
                content=departments_to_json_ld(dept_dicts),
                media_type="application/ld+json",
                headers={"Vary": "Accept"},
            )
    return JSONResponse(content=dept_dicts, headers={"Vary": "Accept"})

@app.get("/v1/departments/{dept_code}/unique-courses")
@cache(expire=3600)
def get_department_unique_courses(dept_code: str, db: Session = Depends(database.get_db)):
    clean_dept = dept_code.strip().upper()
    # Query distinct course_code, title, term_id to minimize row transfer and in-memory deduplication
    courses = db.query(
        models.Course.course_code,
        models.Course.title,
        models.Course.term_id
    ).filter(
        models.Course.dept_kisaadi == clean_dept
    ).distinct().order_by(
        models.Course.course_code,
        models.Course.term_id.desc()
    ).all()
    
    unique_courses = {}
    for code, title, term_id in courses:
        if code not in unique_courses:
            unique_courses[code] = {
                "course_code": code,
                "title": title or "",
                "terms": []
            }
        if term_id and term_id not in unique_courses[code]["terms"]:
            unique_courses[code]["terms"].append(term_id)
        
    return [unique_courses[code] for code in sorted(unique_courses.keys())]

@app.get("/v1/departments/{dept_code}/instructors")
@cache(expire=3600)
def get_department_instructors(dept_code: str, db: Session = Depends(database.get_db)):
    clean_dept = dept_code.strip().upper()
    results = db.query(
        models.Instructor.id,
        models.Instructor.full_name,
        func.max(models.Course.term_id).label("last_term"),
        func.count(models.Course.id).label("course_count"),
        func.count(func.distinct(models.Course.term_id)).label("total_semesters")
    ).join(models.Course).filter(models.Course.dept_kisaadi == clean_dept).group_by(
        models.Instructor.id, models.Instructor.full_name
    ).order_by(func.max(models.Course.term_id).desc()).all()
    
    return [
        {
            "id": r.id,
            "full_name": r.full_name,
            "last_term": r.last_term,
            "course_count": r.course_count,
            "total_semesters": r.total_semesters
        }
        for r in results
    ]

@app.get("/v1/courses/history/{course_code}")
@cache(expire=3600)
def get_course_history(course_code: str, request: Request = None, db: Session = Depends(database.get_db)):
    clean_code = " ".join(course_code.strip().split())
    if not clean_code:
        raise HTTPException(status_code=404, detail="Course history not found")
    
    courses = db.query(models.Course).options(
        defer(models.Course.syllabus_text),
        joinedload(models.Course.instructor),
        selectinload(models.Course.slots).joinedload(models.CourseSlot.room)
    ).filter(
        models.Course.course_code == clean_code.upper()
    ).order_by(models.Course.term_id.desc(), models.Course.section.asc()).limit(1000).all()
    
    if not courses:
        no_spaces = clean_code.replace(" ", "").upper()
        courses = db.query(models.Course).options(
            defer(models.Course.syllabus_text),
            joinedload(models.Course.instructor),
            selectinload(models.Course.slots).joinedload(models.CourseSlot.room)
        ).filter(
            func.upper(func.replace(models.Course.course_code, ' ', '')) == no_spaces
        ).order_by(models.Course.term_id.desc(), models.Course.section.asc()).limit(1000).all()
        
    if not courses:
        raise HTTPException(status_code=404, detail="Course history not found")
        
    result = []
    for c in courses:
        result.append({
            "id": c.id,
            "term_id": c.term_id,
            "section": c.section,
            "title": c.title,
            "instructor": c.instructor.full_name if c.instructor else "TBA",
            "instructor_id": c.instructor_id,
            "credits": c.credits,
            "ects": c.ects,
            "delivery_method": c.delivery_method,
            "has_syllabus": bool(c.has_syllabus),
            "syllabus_url": c.syllabus_url,
            "desc_url": repair_desc_url_query(c.desc_url),
            "slots": [
                {
                    "day": s.day_code,
                    "hour": s.slot_hour,
                    "room": s.room.name if s.room else "N/A",
                    "title": s.slot_title,
                    "session_type": getattr(s, "session_type", None) or "class",
                    "slot_order": getattr(s, "slot_order", idx) if getattr(s, "slot_order", None) is not None else idx,
                }
                for idx, s in enumerate(
                    sorted(c.slots, key=lambda sl: (getattr(sl, "slot_order", 0) or 0, getattr(sl, "id", 0) or 0))
                )
            ]
        })
        
    result.sort(key=lambda x: x['section'] or '')
    result.sort(key=lambda x: x['term_id'], reverse=True)
    if request:
        accept = request.headers.get("accept", "").lower()
        if "text/turtle" in accept or "application/x-turtle" in accept:
            return Response(
                content=course_history_to_turtle(clean_code, result),
                media_type="text/turtle; charset=utf-8",
                headers={"Vary": "Accept"},
            )
        if "application/ld+json" in accept or "application/json-ld" in accept:
            return JSONResponse(
                content=course_history_to_json_ld(clean_code, result),
                media_type="application/ld+json",
                headers={"Vary": "Accept"},
            )
    return JSONResponse(content=result, headers={"Vary": "Accept"})

@app.get("/v1/courses/{course_code}/schedule.ics")
@cache(expire=3600)
def get_course_schedule_ics_feed(
    course_code: str,
    term: str | None = Query(None),
    db: Session = Depends(database.get_db),
):
    clean_code = " ".join(course_code.strip().split())
    if not clean_code:
        raise HTTPException(status_code=404, detail="Course schedule not found")

    resolved_term = _resolve_existing_term_id(db, term.strip()) if term and term.strip() else None

    def _query_courses(filter_expr):
        q = db.query(models.Course).options(
            defer(models.Course.syllabus_text),
            joinedload(models.Course.instructor),
            selectinload(models.Course.slots).joinedload(models.CourseSlot.room),
        ).filter(filter_expr)
        if resolved_term:
            q = q.filter(models.Course.term_id == resolved_term)
        return q.order_by(models.Course.term_id.desc(), models.Course.section.asc()).limit(1000).all()

    courses = _query_courses(models.Course.course_code == clean_code.upper())
    if not courses:
        no_spaces = clean_code.replace(" ", "").upper()
        courses = _query_courses(func.upper(func.replace(models.Course.course_code, " ", "")) == no_spaces)

    if not courses:
        raise HTTPException(status_code=404, detail="Course schedule not found")

    current_term_id = None
    if not resolved_term:
        all_term_ids = [r[0] for r in db.query(models.Term.id).order_by(models.Term.id.desc()).all()]
        current_term_id = resolve_current_term_id(all_term_ids)

    history = []
    for c in courses:
        history.append({
            "id": c.id,
            "term_id": c.term_id,
            "section": c.section,
            "title": c.title,
            "instructor": c.instructor.full_name if c.instructor else "TBA",
            "slots": [
                {
                    "day": s.day_code,
                    "hour": s.slot_hour,
                    "room": s.room.name if s.room else "N/A",
                    "title": s.slot_title,
                    "session_type": getattr(s, "session_type", None) or "class",
                    "slot_order": getattr(s, "slot_order", idx) if getattr(s, "slot_order", None) is not None else idx,
                }
                for idx, s in enumerate(
                    sorted(c.slots, key=lambda sl: (getattr(sl, "slot_order", 0) or 0, getattr(sl, "id", 0) or 0))
                )
            ]
        })
    history.sort(key=lambda x: x['term_id'], reverse=True)
    ics_text = generate_course_schedule_ics(
        clean_code,
        history,
        target_term=resolved_term,
        current_term_id=current_term_id,
    )
    safe_filename = clean_code.replace(" ", "_")
    return Response(
        content=ics_text,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="boun_{safe_filename}_schedule.ics"'}
    )

@app.get("/v1/courses/{course_code}/quota", response_model=list[schemas.QuotaSnapshot])
@cache(expire=60)
def get_course_quota(
    course_code: str,
    term: str | None = Query(None),
    history: bool = Query(False),
    db: Session = Depends(database.get_db)
):
    clean_code = " ".join(course_code.strip().split())
    if not clean_code:
        return []
    nospace_code = clean_code.replace(" ", "").upper()
    code_match = func.upper(func.replace(models.QuotaSnapshot.course_code, " ", "")) == nospace_code

    target_term = _resolve_existing_term_id(db, term.strip()) if term and term.strip() else None
    if not target_term:
        latest_term = db.query(models.QuotaSnapshot.term_id).filter(
            code_match
        ).order_by(models.QuotaSnapshot.term_id.desc()).first()
        if latest_term:
            target_term = latest_term[0]

    query = db.query(models.QuotaSnapshot).filter(code_match)
    if target_term:
        query = query.filter(models.QuotaSnapshot.term_id == target_term)

    if history:
        snapshots = query.order_by(
            models.QuotaSnapshot.captured_at.desc()
        ).limit(200).all()
        return [schemas.QuotaSnapshot.model_validate(s).model_dump() for s in snapshots]

    try:
        row_num = func.row_number().over(
            partition_by=(models.QuotaSnapshot.section, models.QuotaSnapshot.department),
            order_by=models.QuotaSnapshot.captured_at.desc()
        ).label("rn")

        ranked_subq = query.with_entities(
            models.QuotaSnapshot.id.label("snapshot_id"),
            row_num
        ).subquery()

        snapshots = db.query(models.QuotaSnapshot).join(
            ranked_subq,
            models.QuotaSnapshot.id == ranked_subq.c.snapshot_id
        ).filter(
            ranked_subq.c.rn == 1
        ).all()
    except Exception as e:
        logger.error(f"Failed to query quota snapshots for {clean_code}: {e}")
        raise HTTPException(status_code=500, detail="Database error retrieving quota snapshots")

    snapshots.sort(key=lambda x: (x.section or '', x.department or ''))
    return [schemas.QuotaSnapshot.model_validate(s).model_dump() for s in snapshots]

@app.get("/v1/courses/{course_code}/changes", response_model=list[schemas.CourseChange])
@cache(expire=60)
def get_course_changes(
    course_code: str,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(database.get_db)
):
    clean_code = " ".join(course_code.strip().split())
    if not clean_code:
        return []
    nospace_code = clean_code.replace(" ", "").upper()

    changes = db.query(models.CourseChange).filter(
        func.upper(func.replace(models.CourseChange.course_code, " ", "")) == nospace_code
    ).order_by(
        models.CourseChange.timestamp.desc()
    ).limit(limit).all()

    return [schemas.CourseChange.model_validate(c).model_dump() for c in changes]

@app.get("/.well-known/void")
@app.get("/v1/void.ttl")
@cache(expire=86400)
def get_void_dataset_description():
    return Response(
        content=generate_void_description(base_url=PUBLIC_BASE_URL),
        media_type="text/turtle; charset=utf-8",
        headers={"Vary": "Accept"},
    )

@app.get("/v1/catalog.jsonld")
@cache(expire=86400)
def get_dcat_catalog():
    return JSONResponse(
        content=generate_dcat_catalog_jsonld(base_url=PUBLIC_BASE_URL),
        media_type="application/ld+json",
        headers={"Vary": "Accept"},
    )

_OPTIMIZER_RATE_LIMIT = 20
_OPTIMIZER_RATE_WINDOW_SECONDS = 60.0
_OPTIMIZER_RATE_MAX_IPS = 10000
_optimizer_rate_buckets: OrderedDict[str, deque[float]] = OrderedDict()
_optimizer_rate_lock = threading.Lock()


class _WebhookLockContentionError(RuntimeError):
    """Raised when the PostgreSQL sync advisory lock stays busy past retry budget."""


@contextmanager
def _open_isolated_db_session():
    """Open a thread-local SQLAlchemy Session, honoring test dependency overrides."""
    override = app.dependency_overrides.get(database.get_db)
    if override is not None:
        gen = override()
        session = next(gen)
        try:
            yield session
        finally:
            with suppress(Exception):
                next(gen, None)
            with suppress(Exception):
                gen.close()
        return

    session = database.SessionLocal()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _extract_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first_hop = forwarded.split(",", 1)[0].strip()
        if first_hop:
            return first_hop
    real_ip = request.headers.get("x-real-ip")
    if real_ip and real_ip.strip():
        return real_ip.strip()
    return request.client.host if request.client else "unknown"


def _check_memory_rate_limit(client_ip: str, now_mono: float) -> None:
    cutoff = now_mono - _OPTIMIZER_RATE_WINDOW_SECONDS
    with _optimizer_rate_lock:
        bucket = _optimizer_rate_buckets.get(client_ip)
        if bucket is None:
            while len(_optimizer_rate_buckets) >= _OPTIMIZER_RATE_MAX_IPS:
                _optimizer_rate_buckets.popitem(last=False)
            bucket = deque()
            _optimizer_rate_buckets[client_ip] = bucket
        else:
            _optimizer_rate_buckets.move_to_end(client_ip)
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= _OPTIMIZER_RATE_LIMIT:
            raise HTTPException(
                status_code=429,
                detail="Rate limit exceeded for schedule optimizer",
                headers={"Retry-After": "60"},
            )
        bucket.append(now_mono)


async def _check_optimizer_rate_limit(request: Request) -> None:
    client_ip = _extract_client_ip(request)
    redis_client = getattr(app.state, "redis", None)
    if redis_client is not None:
        try:
            key = f"rl:optimizer:{client_ip}"
            count = await redis_client.incr(key)
            if count == 1:
                await redis_client.expire(key, int(_OPTIMIZER_RATE_WINDOW_SECONDS))
            if count > _OPTIMIZER_RATE_LIMIT:
                raise HTTPException(
                    status_code=429,
                    detail="Rate limit exceeded for schedule optimizer",
                    headers={"Retry-After": "60"},
                )
            return
        except HTTPException:
            raise
        except Exception:
            pass
    _check_memory_rate_limit(client_ip, time.monotonic())


def _fetch_optimizer_sections_isolated(
    term_id: str,
    course_codes: list[str],
) -> dict[str, Any]:
    with _open_isolated_db_session() as db:
        return fetch_course_sections(db, term_id, course_codes)


@app.post("/v1/optimizer/schedule", response_model=schemas.ScheduleOptimizationResponse)
async def optimize_schedule(
    opt_request: schemas.ScheduleOptimizationRequest,
    request: Request,
):
    """
    Deterministic Constraint Satisfaction Problem (CSP) schedule solver.
    Evaluates section slot permutations, eliminates conflicts, and optimizes
    for minimal gap hours, reduced campus days, and confirmed instructors.
    """
    await _check_optimizer_rate_limit(request)
    required_codes, elective_pool = prepare_requested_course_codes(opt_request)
    if not required_codes and opt_request.num_electives_needed == 0:
        return solve_schedule_from_sections({}, opt_request)

    sections_by_course = await asyncio.to_thread(
        _fetch_optimizer_sections_isolated,
        opt_request.term_id,
        required_codes + elective_pool,
    )
    return await asyncio.to_thread(solve_schedule_from_sections, sections_by_course, opt_request)


_SYNC_ADVISORY_LOCK_ID = 4288192


async def _clear_fastapi_cache_safely() -> None:
    with suppress(Exception):
        backend = FastAPICache.get_backend()
        redis_client = getattr(backend, "redis", None)
        prefix = FastAPICache.get_prefix() or "fastapi-cache"
        if redis_client is not None and hasattr(redis_client, "scan_iter"):
            batch: list[Any] = []
            async for key in redis_client.scan_iter(match=f"{prefix}:*", count=500):
                batch.append(key)
                if len(batch) >= 500:
                    await redis_client.delete(*batch)
                    batch.clear()
            if batch:
                await redis_client.delete(*batch)
            return
        await FastAPICache.clear()


def _parse_webhook_deltas(payload: Any) -> list[dict[str, Any]]:
    deltas = payload.get("deltas") if isinstance(payload, dict) and "deltas" in payload else payload
    if isinstance(deltas, list):
        return deltas
    return [deltas] if isinstance(deltas, dict) else []


async def _read_bounded_body(request: Request, max_bytes: int) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > max_bytes:
        raise HTTPException(status_code=413, detail="Webhook payload exceeds 2 MiB limit")
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(status_code=413, detail="Webhook payload exceeds 2 MiB limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _acquire_pg_advisory_xact_lock(db: Session, timeout_seconds: float = 3.0) -> None:
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return
    deadline = time.monotonic() + timeout_seconds
    backoff = 0.05
    while True:
        acquired = bool(
            db.execute(
                text("SELECT pg_try_advisory_xact_lock(:lock_id)"),
                {"lock_id": _SYNC_ADVISORY_LOCK_ID},
            ).scalar()
        )
        if acquired:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _WebhookLockContentionError("Sync advisory lock busy")
        time.sleep(min(backoff, remaining))
        backoff = min(backoff * 2, 0.5)


def _fetch_remote_catalog(base_url: str, headers: dict[str, str], course_code: str) -> dict[str, Any] | None:
    norm = normalize_code(course_code) or course_code
    url = f"{base_url}/catalog/{urllib.parse.quote(norm, safe='')}"
    with httpx.Client(timeout=5.0, headers=headers) as client:
        resp = client.get(url)
        if resp.status_code != 200:
            return None
        data = resp.json()
        return data if isinstance(data, dict) else None


def _match_remote_course_id(items: list[dict[str, Any]], compact: str, norm_sec: str | None) -> int | None:
    for item in items:
        if normalize_code_compact(item.get("course_code")) != compact:
            continue
        if norm_sec is None or normalize_section(item.get("section")) == norm_sec:
            return item.get("id")
    return None


def _fetch_remote_syllabus(
    base_url: str,
    headers: dict[str, str],
    term_id: str,
    course_code: str,
    section: str | None,
) -> str | None:
    compact = normalize_code_compact(course_code) or course_code
    norm_sec = normalize_section(section)
    with httpx.Client(timeout=5.0, headers=headers) as client:
        resp = client.get(
            f"{base_url}/courses",
            params={"term": term_id, "course_code": compact, "size": 50},
        )
        if resp.status_code != 200:
            return None
        items = (resp.json() or {}).get("items") or []
        matched_id = _match_remote_course_id(items, compact, norm_sec)
        if matched_id is None:
            return None
        content_resp = client.get(f"{base_url}/courses/{matched_id}/content")
        if content_resp.status_code != 200:
            return None
        text_val = (content_resp.json() or {}).get("syllabus_text")
        return str(text_val).strip() if text_val else None


def _build_webhook_enrichment_fetchers() -> tuple[
    Callable[[str], dict[str, Any] | None] | None,
    Callable[[str, str, str | None], str | None] | None,
]:
    base_url = os.getenv("SCRAPER_API_URL", "").strip().rstrip("/")
    if not base_url:
        return None, None
    token = (os.getenv("SCRAPER_FEED_TOKEN") or "").strip()
    headers = {"Accept": "application/json", "User-Agent": "boun-archive-webhook/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
        headers["X-Feed-Token"] = token
    return (
        lambda course_code: _fetch_remote_catalog(base_url, headers, course_code),
        lambda term_id, course_code, section: _fetch_remote_syllabus(base_url, headers, term_id, course_code, section),
    )


def _apply_webhook_deltas_locked(
    deltas: list[dict[str, Any]],
    meili_index: Any,
    catalog_fetcher: Callable[[str], dict[str, Any] | None] | None,
    syllabus_fetcher: Callable[[str, str, str | None], str | None] | None,
) -> list[int]:
    with _open_isolated_db_session() as db:
        _acquire_pg_advisory_xact_lock(db)
        return apply_deltas_batch(
            db,
            deltas,
            meili_index=meili_index,
            dry_run=False,
            catalog_fetcher=catalog_fetcher,
            syllabus_fetcher=syllabus_fetcher,
        )


def _record_webhook_summary_locked(payload: dict[str, Any]) -> None:
    with _open_isolated_db_session() as db:
        _acquire_pg_advisory_xact_lock(db)
        record_scrape_summary(db, payload, False)


def _verify_webhook_request(request: Request, raw_body: bytes) -> str | None:
    signature = request.headers.get("x-boun-signature")
    timestamp = request.headers.get("x-boun-timestamp")
    header_event = request.headers.get("x-boun-event")
    secret = os.getenv("WEBHOOK_SECRET")
    if secret and secret.strip() and (not timestamp or not timestamp.strip()):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")
    if not verify_webhook_signature(
        raw_body,
        signature,
        secret,
        timestamp=timestamp,
        event_type=header_event,
    ):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")
    return header_event


async def _ingest_webhook_deltas(deltas: list[dict[str, Any]], meili_index: Any) -> list[int]:
    catalog_fetcher, syllabus_fetcher = _build_webhook_enrichment_fetchers()
    try:
        return await asyncio.to_thread(
            _apply_webhook_deltas_locked,
            deltas,
            meili_index,
            catalog_fetcher,
            syllabus_fetcher,
        )
    except _WebhookLockContentionError:
        raise HTTPException(
            status_code=503,
            detail="Database sync lock contended; retry shortly",
            headers={"Retry-After": "5"},
        )


@app.post("/v1/webhooks/scraper")
async def handle_scraper_webhook(request: Request):
    """
    Real-time webhook ingestion endpoint for upstream boun-scrape events.
    Receives and processes HMAC-SHA256 signed delta change events and scrape completion summaries.
    """
    raw_body = await _read_bounded_body(request, _MAX_WEBHOOK_BODY_BYTES)
    header_event = _verify_webhook_request(request, raw_body)

    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Malformed JSON payload: {e}")

    event_type = header_event or (payload.get("event") if isinstance(payload, dict) else "")

    meili_index = None
    with suppress(Exception):
        meili_index = MEILI_CLIENT.index("courses")

    # 1. Delta Changes Event
    if event_type == "courses.deltas" or (isinstance(payload, dict) and "deltas" in payload):
        deltas = _parse_webhook_deltas(payload)
        touched_ids = await _ingest_webhook_deltas(deltas, meili_index)
        await _clear_fastapi_cache_safely()
        return {
            "status": "ok",
            "event": "courses.deltas",
            "received_count": len(deltas),
            "touched_courses": len(touched_ids),
            "touched_course_ids": touched_ids,
        }

    # 2. Scrape Completion Summary Event
    if event_type == "scrape.summary" or (isinstance(payload, dict) and "run_id" in payload and "status" in payload):
        try:
            await asyncio.to_thread(_record_webhook_summary_locked, payload)
        except _WebhookLockContentionError:
            raise HTTPException(
                status_code=503,
                detail="Database sync lock contended; retry shortly",
                headers={"Retry-After": "5"},
            )
        try:
            changes_detected = int(payload.get("changes_detected") or 0)
        except (TypeError, ValueError):
            changes_detected = 0
        if changes_detected > 0:
            await _clear_fastapi_cache_safely()
        return {
            "status": "ok",
            "event": "scrape.summary",
            "run_id": payload.get("run_id"),
            "term": payload.get("term"),
            "changes_detected": changes_detected,
        }

    # 3. Direct Single Delta (fallback)
    if isinstance(payload, dict) and payload.get("change_type") and payload.get("course_code"):
        touched_ids = await _ingest_webhook_deltas([payload], meili_index)
        await _clear_fastapi_cache_safely()
        return {
            "status": "ok",
            "event": "course.delta",
            "touched_courses": len(touched_ids),
            "touched_course_ids": touched_ids,
        }

    return {
        "status": "ignored",
        "detail": f"Unrecognized webhook event type: '{event_type}'",
    }


@app.get("/v1/system/sync-status")
def get_sync_status(db: Session = Depends(database.get_db)):
    """
    Integration observability endpoint reporting health, cursors, and lag.
    """
    total_courses = db.query(func.count(models.Course.id)).scalar() or 0
    total_terms = db.query(func.count(models.Term.id)).scalar() or 0
    total_depts = db.query(func.count(models.Department.kisaadi)).scalar() or 0
    latest_term = db.query(models.Term).order_by(models.Term.id.desc()).first()

    sync_states = db.query(models.SyncState).all()
    cursors = {
        s.feed_name: {
            "last_cursor": s.last_cursor,
            "updated_at": s.updated_at.isoformat() if s.updated_at else None
        }
        for s in sync_states
    }

    scraper_url = os.getenv("SCRAPER_API_URL", "https://scraper.bountools.com/api/v1")

    return {
        "status": "healthy",
        "service": "boun-archive",
        "timestamp": datetime.now(UTC).isoformat(),
        "upstream_scraper": {
            "url": scraper_url,
        },
        "database": {
            "total_courses": total_courses,
            "total_terms": total_terms,
            "total_departments": total_depts,
            "latest_term": latest_term.id if latest_term else None,
        },
        "cursors": cursors
    }


