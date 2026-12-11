"""Core synchronization and webhook ingestion utilities for boun-archive.

Provides shared domain parsing, idempotent database upserts, Meilisearch
document formatting, and HMAC-SHA256 signature verification used by both the
REST webhook endpoints and the background ingestion daemon.
"""

import hashlib
import hmac
import json
import logging
import math
import os
import re
import unicodedata
import urllib.parse
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import func, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session, joinedload, object_session, selectinload

from . import models

logger = logging.getLogger(__name__)

VALID_DAYS = {"M", "T", "W", "Th", "F", "St", "Su"}

SessionType = Literal["class", "ps", "lab"]
VALID_SESSION_TYPES: frozenset[str] = frozenset({"class", "ps", "lab"})
_ASCII_FOLD_TABLE = str.maketrans(
    {
        "İ": "i",
        "I": "i",
        "ı": "i",
        "Ş": "s",
        "ş": "s",
        "Ğ": "g",
        "ğ": "g",
        "Ü": "u",
        "ü": "u",
        "Ö": "o",
        "ö": "o",
        "Ç": "c",
        "ç": "c",
    }
)
_PS_LABEL_RE = re.compile(r"^(?:p\.?\s*s\.?|problem\s+session|uygulama)(?:\s*\d+)?$")
_LAB_LABEL_RE = re.compile(r"^(?:lab(?:oratory|oratuvar)?\.?)(?:\s*\d+)?$")


_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200d\ufeff]")


def fold_turkish_ascii(value: str | None) -> str:
    """Fold Turkish and Latin diacritics into normalized lowercase ASCII for search matching."""
    if not value:
        return ""
    cleaned = _ZERO_WIDTH_RE.sub("", str(value))
    translated = cleaned.translate(_ASCII_FOLD_TABLE)
    decomposed = unicodedata.normalize("NFKD", translated)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return " ".join(stripped.casefold().split()).strip()


_ascii_fold_label = fold_turkish_ascii


def _score_instructor_name(
    folded_name: str,
    folded_q: str,
    tokens: list[str],
    word_prefix: bool,
) -> int | None:
    words = folded_name.split()
    matched = (
        all(any(w.startswith(tok) for w in words) for tok in tokens)
        if word_prefix
        else all(tok in folded_name for tok in tokens)
    )
    if not matched:
        return None
    if folded_name == folded_q:
        return 0
    if folded_name.startswith(folded_q):
        return 1
    if any(word.startswith(tokens[0]) for word in words):
        return 2
    return 3


def search_instructors_folded(
    db: Session,
    query_text: str,
    *,
    word_prefix: bool = False,
    max_results: int | None = None,
) -> list[tuple[int, str]]:
    """Token-AND diacritic-insensitive instructor search with deterministic relevance ranking."""
    folded_q = fold_turkish_ascii(query_text)
    tokens = folded_q.split()
    if not tokens or (word_prefix and len(folded_q) < 2):
        return []

    scored: list[tuple[int, str, int, str]] = []
    # mimodept: in-memory instructor fold scan <- <=20k instructors (~2.6k today) -> add indexed search_name column if instructors > 20k
    for inst_id, full_name in db.query(models.Instructor.id, models.Instructor.full_name).all():
        if not full_name:
            continue
        folded_name = fold_turkish_ascii(full_name)
        rank = _score_instructor_name(folded_name, folded_q, tokens, word_prefix)
        if rank is not None:
            scored.append((rank, folded_name, inst_id, full_name))

    scored.sort(key=lambda row: (row[0], row[1], row[2]))
    if max_results is not None:
        scored = scored[:max_results]
    return [(inst_id, full_name) for _, _, inst_id, full_name in scored]


def normalize_session_type(
    raw_type: Any = None,
    slot_title: str | None = None,
    course_title: str | None = None,
) -> SessionType:
    """Classify a course slot into strict 'class' | 'ps' | 'lab' at the ingestion boundary."""
    if isinstance(raw_type, str):
        cand = raw_type.strip().lower()
        if cand in VALID_SESSION_TYPES:
            return cand  # type: ignore[return-value]

    clean_slot = _ascii_fold_label(slot_title)
    if not clean_slot:
        return "class"
    clean_course = _ascii_fold_label(course_title)
    if clean_course and clean_slot == clean_course:
        return "class"
    if _PS_LABEL_RE.fullmatch(clean_slot):
        return "ps"
    if _LAB_LABEL_RE.fullmatch(clean_slot):
        return "lab"
    return "class"


def clean_int(val: Any) -> int | None:
    """Cleanly parse integer values, handling None and floats."""
    if val is None or isinstance(val, bool):
        return None
    try:
        if isinstance(val, (int, float)):
            if not math.isfinite(float(val)):
                return None
            return int(val)
        val_str = str(val).strip()
        if not val_str:
            return None
        parsed = float(val_str)
        if not math.isfinite(parsed):
            return None
        return int(parsed)
    except (ValueError, TypeError):
        return None


def clean_float(val: Any) -> float | None:
    """Cleanly parse numeric/float values (e.g., 7.5 ECTS), rejecting NaN/Inf."""
    if val is None or isinstance(val, bool):
        return None
    cleaned = str(val).strip().replace(",", ".")
    if not cleaned:
        return None
    try:
        parsed = float(cleaned)
    except (ValueError, TypeError):
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


def normalize_code(code: str | None) -> str | None:
    """Normalize course codes to standard single-spaced uppercase strings."""
    if not code:
        return None
    return " ".join(str(code).split()).strip().upper()


def normalize_code_compact(code: str | None) -> str | None:
    """Normalize course codes to compact uppercase without whitespace (e.g. 'CMPE150')."""
    if not code:
        return None
    compact = re.sub(r"\s+", "", str(code)).strip().upper()
    return compact or None


def normalize_section(section: Any) -> str | None:
    """Normalize section tokens, preserving two-character strings."""
    if section is None:
        return None
    sec_str = str(section).strip()
    return sec_str if sec_str else None


_DEV_ENVIRONMENTS: frozenset[str] = frozenset({"development", "dev", "test", "testing", "local"})


def _is_timestamp_within_window(timestamp: str, max_age_seconds: int) -> bool:
    clean_ts = timestamp.strip()
    if not clean_ts:
        return False
    try:
        parsed = datetime.fromisoformat(clean_ts.replace("Z", "+00:00"))
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    age_seconds = abs((datetime.now(UTC) - parsed.astimezone(UTC)).total_seconds())
    return age_seconds <= max_age_seconds


def verify_webhook_signature(
    raw_body: bytes,
    signature: str | None,
    secret: str | None,
    *,
    timestamp: str | None = None,
    event_type: str | None = None,
    max_age_seconds: int = 300,
) -> bool:
    """Verify HMAC-SHA256 signature from boun-scrape WebhookDispatcher.

    When `timestamp` is provided, enforces UTC replay window (`+-max_age_seconds`)
    and verifies HMAC over `'{timestamp}.{event_type}.{raw_body}'`.
    Fails closed by default when `secret` is unset unless `ALLOW_INSECURE_WEBHOOK=1`
    is explicitly set in a non-production environment.
    """
    if not secret or not secret.strip():
        env = os.getenv("ENVIRONMENT", "development").strip().lower()
        if env not in _DEV_ENVIRONMENTS:
            return False
        return os.getenv("ALLOW_INSECURE_WEBHOOK", "").strip().lower() in ("1", "true", "yes")
    if not signature:
        return False
    signed_payload = raw_body
    if timestamp is not None:
        if not _is_timestamp_within_window(timestamp, max_age_seconds):
            return False
        signed_payload = f"{timestamp}.{event_type or ''}.".encode() + raw_body
    computed = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    clean_sig = signature.removeprefix("sha256=").strip()
    return hmac.compare_digest(computed.lower(), clean_sig.lower())


def _parse_term_parts(term_id: str) -> tuple[str, int]:
    """Split a term identifier into `(academic_year, semester_num)`."""
    if "-" in term_id:
        parts = term_id.rsplit("-", 1)
        return parts[0], clean_int(parts[1]) or 1
    if "/" in term_id:
        parts = term_id.rsplit("/", 1)
        return parts[0], clean_int(parts[1]) or 1
    return term_id, 1


def _get_cached_term(
    session: Session,
    term_id: str,
    term_cache: set[str] | dict[str, Any] | None,
) -> models.Term | None:
    """Resolve an already-cached term from either a dict or set cache."""
    if isinstance(term_cache, dict) and term_id in term_cache:
        cached = term_cache[term_id]
        if isinstance(cached, models.Term):
            return cached
    if isinstance(term_cache, set) and term_id in term_cache:
        term_in_session = session.get(models.Term, term_id) if hasattr(session, "get") else None
        return term_in_session or session.query(models.Term).filter(models.Term.id == term_id).first()
    return None


def ensure_term(
    session: Session,
    term_id: str,
    term_cache: set[str] | dict[str, Any] | None = None,
) -> models.Term:
    """Ensure academic term exists in database, supporting dict or set caches."""
    cached_term = _get_cached_term(session, term_id, term_cache)
    if cached_term is not None:
        return cached_term

    term = session.query(models.Term).filter(models.Term.id == term_id).first()
    if not term:
        year, sem = _parse_term_parts(term_id)
        term = models.Term(id=term_id, academic_year=year, semester_num=sem)
        session.add(term)
        session.flush()

    if isinstance(term_cache, set):
        term_cache.add(term_id)
    elif isinstance(term_cache, dict):
        term_cache[term_id] = term
    return term


def _maybe_upgrade_department_name(
    session: Session,
    dept: models.Department,
    bolum: str | None,
) -> None:
    """Upgrade placeholder department name (where `bolum == kisaadi`) when resolved."""
    if bolum and dept.bolum == dept.kisaadi and bolum != dept.bolum:
        dept.bolum = bolum
        session.flush()


def _resolve_cached_department(
    session: Session,
    clean_kisaadi: str,
    bolum: str | None,
    dept_cache: dict[str, str] | dict[str, models.Department] | None,
) -> models.Department | None:
    """Resolve department from either `Dict[str, Department]` or legacy `Dict[str, str]`."""
    if dept_cache is None or clean_kisaadi not in dept_cache:
        return None
    cached = dept_cache[clean_kisaadi]
    if isinstance(cached, models.Department):
        _maybe_upgrade_department_name(session, cached, bolum)
        return cached
    if isinstance(cached, str):
        dept_in_session = session.get(models.Department, clean_kisaadi) if hasattr(session, "get") else None
        dept = dept_in_session or session.query(models.Department).filter(
            models.Department.kisaadi == clean_kisaadi
        ).first()
        if dept:
            _maybe_upgrade_department_name(session, dept, bolum)
            dept_cache[clean_kisaadi] = dept.bolum
            return dept
    return None


def ensure_department(
    session: Session,
    dept_kisaadi: str,
    bolum: str | None = None,
    dept_cache: dict[str, str] | dict[str, models.Department] | None = None,
) -> models.Department | None:
    """Ensure academic department exists, rejecting invalid numeric codes."""
    if not dept_kisaadi or not str(dept_kisaadi).strip():
        return None
    clean_kisaadi = str(dept_kisaadi).strip().upper()[:10]
    if any(ch.isdigit() for ch in clean_kisaadi):
        return None

    cached_dept = _resolve_cached_department(session, clean_kisaadi, bolum, dept_cache)
    if cached_dept is not None:
        return cached_dept

    dept = session.query(models.Department).filter(models.Department.kisaadi == clean_kisaadi).first()
    if not dept:
        dept = models.Department(kisaadi=clean_kisaadi, bolum=bolum or clean_kisaadi)
        session.add(dept)
        session.flush()
    else:
        _maybe_upgrade_department_name(session, dept, bolum)

    if dept_cache is not None:
        dept_cache[clean_kisaadi] = dept
    return dept


def ensure_instructor(
    session: Session,
    full_name: str | None,
    inst_cache: dict[str, int] | None = None
) -> int | None:
    """Ensure instructor exists and return instructor ID."""
    if not full_name or not full_name.strip() or full_name.strip().upper() in ("STAFF", "TBA", "OFFERED", "NONE"):
        return None
    name = full_name.strip()
    if inst_cache is not None and name in inst_cache:
        return inst_cache[name]

    inst = session.query(models.Instructor).filter(models.Instructor.full_name == name).first()
    if not inst:
        inst = models.Instructor(full_name=name)
        session.add(inst)
        session.flush()

    if inst_cache is not None:
        inst_cache[name] = inst.id
    return inst.id


_ROOM_PLACEHOLDER_VALUES = frozenset({"TBA", "N/A", "NONE", "NULL"})


def normalize_room_name(room_name: str | None) -> str | None:
    """Normalize classroom names, stripping trailing dots and rejecting punctuation-only placeholders."""
    if not room_name:
        return None
    name = " ".join(str(room_name).split()).strip()
    if not name or name.upper() in _ROOM_PLACEHOLDER_VALUES:
        return None
    name = name.rstrip(".").strip()
    if not name or name.upper() in _ROOM_PLACEHOLDER_VALUES:
        return None
    if not any(ch.isalnum() for ch in name):
        return None
    return name


def ensure_room(
    session: Session,
    room_name: str | None,
    room_cache: dict[str, int] | None = None
) -> int | None:
    """Ensure classroom exists and return room ID."""
    name = normalize_room_name(room_name)
    if not name:
        return None
    if room_cache is not None and name in room_cache:
        return room_cache[name]

    room = session.query(models.Room).filter(models.Room.name == name).first()
    if not room:
        room = models.Room(name=name)
        session.add(room)
        session.flush()

    if room_cache is not None:
        room_cache[name] = room.id
    return room.id


_DAY_SORT_ORDER: dict[str, int] = {
    "M": 0,
    "T": 1,
    "W": 2,
    "Th": 3,
    "F": 4,
    "St": 5,
    "Su": 6,
}


def _normalize_day_code(day_raw: str) -> str | None:
    if day_raw in VALID_DAYS:
        return day_raw
    cap = day_raw.capitalize()
    return cap if cap in VALID_DAYS else None


def _parse_raw_slots(
    slots_payload: list[dict[str, Any]],
    course_title: str | None = None,
) -> list[dict[str, Any]]:
    """Validate and normalize raw slot dicts losslessly without room fabrication."""
    parsed_slots: list[dict[str, Any]] = []
    for s in slots_payload:
        if not isinstance(s, dict):
            continue
        slot_hour = clean_int(s.get("hour") if s.get("hour") is not None else s.get("slot_hour"))
        if slot_hour is None or slot_hour < 1 or slot_hour > 14:
            continue
        day_raw = (s.get("day") or s.get("day_code") or "").strip()
        day_code = _normalize_day_code(day_raw) if day_raw else None
        if not day_code:
            continue
        clean_room = normalize_room_name(s.get("room") or s.get("room_name"))
        raw_order = clean_int(s.get("slot_order"))
        slot_order = raw_order if raw_order is not None and raw_order >= 0 else len(parsed_slots)
        slot_title = s.get("slot_title")
        if slot_title is None and "title" in s:
            slot_title = s.get("title")
        session_type = normalize_session_type(s.get("session_type"), slot_title, course_title)
        raw_inst = (s.get("instructor") or "").strip() or None
        parsed_slots.append(
            {
                "day_code": day_code,
                "slot_hour": slot_hour,
                "slot_title": slot_title,
                "session_type": session_type,
                "slot_order": slot_order,
                "room_name": clean_room,
                "instructor": raw_inst,
            }
        )
    return parsed_slots


def _sync_course_slots(
    session: Session,
    course_id: int,
    slots_payload: list[dict[str, Any]] | None,
    room_cache: dict[str, int],
    dry_run: bool = False,
    inst_cache: dict[str, int] | None = None,
    course_title: str | None = None,
) -> None:
    """Sync course slots losslessly, preserving upstream slot_order and exact per-slot rooms."""
    if slots_payload is None or dry_run:
        return

    session.query(models.CourseSlot).filter(models.CourseSlot.course_id == course_id).delete(synchronize_session="fetch")
    parsed_slots = _parse_raw_slots(slots_payload, course_title=course_title)

    for ps in parsed_slots:
        room_id = ensure_room(session, ps["room_name"], room_cache) if ps["room_name"] else None
        slot_inst_id = ensure_instructor(session, ps["instructor"], inst_cache) if ps["instructor"] else None
        session.add(
            models.CourseSlot(
                course_id=course_id,
                day_code=ps["day_code"],
                slot_hour=ps["slot_hour"],
                slot_title=ps["slot_title"],
                session_type=ps["session_type"],
                slot_order=ps["slot_order"],
                room_id=room_id,
                instructor_id=slot_inst_id,
            )
        )

    session.flush()


def _parse_shifted_hours(raw_delivery: str) -> list[int]:
    """Parse concatenated period digits (1..14) from shifted delivery_method strings."""
    if not raw_delivery.isdigit():
        return []
    hours: list[int] = []
    i = 0
    n = len(raw_delivery)
    while i < n:
        if (
            i + 2 <= n
            and 10 <= int(raw_delivery[i : i + 2]) <= 14
            and (raw_delivery[i + 1] == "0" or i + 2 == n or raw_delivery[i + 2] != "0")
        ):
            hours.append(int(raw_delivery[i : i + 2]))
            i += 2
            continue
        one = int(raw_delivery[i])
        if 1 <= one <= 9:
            hours.append(one)
        i += 1
    return hours


def _sanitize_shifted_payload(val_payload: dict[str, Any]) -> dict[str, Any]:
    """
    Self-healing normalizer for upstream scraper table parsing shifts.
    Detects when table columns were shifted (e.g. instructor='Info', slots broken into character array).
    Reconstructs instructor name, slot hours, and rooms without failing ingestion.
    """
    if not isinstance(val_payload, dict):
        return val_payload

    raw_inst = (val_payload.get("instructor") or "").strip()
    raw_delivery = str(val_payload.get("delivery_method") or "").strip()
    raw_exam_date = (val_payload.get("exam_date") or "").strip()
    slots = val_payload.get("slots") or val_payload.get("course_slots") or []

    is_shifted = (
        raw_inst.lower() in ("info", "detay", "details") and
        len(slots) > 0 and
        not any(clean_int(s.get("hour") or s.get("slot_hour")) is not None for s in slots) and
        all(len(str(s.get("day", s.get("day_code", "")))) == 1 for s in slots)
    )

    if not is_shifted:
        return val_payload

    p = dict(val_payload)
    reconstructed_inst = "".join(s.get("day", s.get("day_code", "")) for s in slots if s.get("day") or s.get("day_code")).strip()
    p["instructor"] = reconstructed_inst if reconstructed_inst else "TBA"

    hours = []
    if raw_delivery.isdigit():
        hours = _parse_shifted_hours(raw_delivery)
        p["delivery_method"] = ""

    rooms = [r.strip() for r in raw_exam_date.split("|") if r.strip()]
    new_slots = []
    if hours:
        course_title = p.get("course_name") or p.get("title")
        for idx, hr in enumerate(hours):
            room_str = rooms[idx] if idx < len(rooms) else ""
            parts = room_str.split(None, 1)
            if parts and parts[0] in VALID_DAYS:
                day_code = parts[0]
                room_val = parts[1] if len(parts) > 1 else ""
            else:
                day_code = "M"
                room_val = room_str
            existing_slot = slots[idx] if idx < len(slots) and isinstance(slots[idx], dict) else {}
            preserved_title = existing_slot.get("slot_title") or course_title
            new_slots.append({
                "day": day_code,
                "hour": hr,
                "room": room_val,
                "slot_title": preserved_title,
                "session_type": normalize_session_type(existing_slot.get("session_type"), preserved_title, course_title),
                "slot_order": idx,
                "instructor": reconstructed_inst,
            })
    p["slots"] = new_slots
    return p


_COURSE_ENRICHMENT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("desc_url", "TEXT"),
    ("syllabus_url", "TEXT"),
    ("syllabus_hash", "VARCHAR(64)"),
    ("syllabus_text", "TEXT"),
    ("has_syllabus", "BOOLEAN DEFAULT FALSE NOT NULL"),
)

_COURSE_SLOT_TYPED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("session_type", "VARCHAR(16) DEFAULT 'class' NOT NULL"),
    ("slot_order", "INTEGER DEFAULT 0 NOT NULL"),
    ("instructor_id", "INTEGER"),
)


def _widen_pg_change_columns(engine: Any) -> None:
    """Idempotently widen legacy CourseChange column limits on PostgreSQL only when needed."""
    if getattr(getattr(engine, "dialect", None), "name", None) != "postgresql":
        return
    try:
        cols = {c["name"]: c for c in sa_inspect(engine).get_columns("course_changes")}
        ct_len = getattr(cols.get("change_type", {}).get("type"), "length", None)
        det_type = str(cols.get("details", {}).get("type", "")).upper()
        stmts: list[str] = []
        if ct_len is not None and ct_len < 32:
            stmts.append("ALTER TABLE course_changes ALTER COLUMN change_type TYPE VARCHAR(32)")
        if "TEXT" not in det_type:
            stmts.append("ALTER TABLE course_changes ALTER COLUMN details TYPE TEXT")
        if stmts:
            with engine.begin() as conn:
                for stmt in stmts:
                    conn.execute(text(stmt))
    except Exception as e:
        logger.warning("Could not widen course_changes columns: %s", e)


def ensure_schema_columns(engine: Any) -> None:
    """Ensure tables and additive columns exist on SQLite; never run runtime DDL on PostgreSQL."""
    is_pg = getattr(getattr(engine, "dialect", None), "name", None) == "postgresql"
    inspector = sa_inspect(engine)
    if is_pg:
        if not inspector.has_table("alembic_version"):
            logger.warning(
                "PostgreSQL schema missing alembic_version; skipping runtime DDL (init_all.py owns PG DDL)."
            )
        return

    models.Base.metadata.create_all(bind=engine)
    inspector = sa_inspect(engine)
    existing_cols = {c["name"] for c in inspector.get_columns("courses")}
    missing = [(col, ddl) for col, ddl in _COURSE_ENRICHMENT_COLUMNS if col not in existing_cols]
    existing_slot_cols = {c["name"] for c in inspector.get_columns("course_slots")}
    missing_slot_cols = [(col, ddl) for col, ddl in _COURSE_SLOT_TYPED_COLUMNS if col not in existing_slot_cols]
    if missing or missing_slot_cols:
        with engine.begin() as conn:
            for col, ddl in missing:
                conn.execute(text(f"ALTER TABLE courses ADD COLUMN {col} {ddl}"))
            for col, ddl in missing_slot_cols:
                conn.execute(text(f"ALTER TABLE course_slots ADD COLUMN {col} {ddl}"))


_SECT_PARAM_CORRUPTION_RE = re.compile(r"(?:\u00a7|%C2%A7|%A7)ion=", re.IGNORECASE)


def repair_desc_url_query(val: str | None) -> str | None:
    """Repair HTML-entity `&section=` -> `§ion=` / `%C2%A7ion=` query corruption in place."""
    if not val or not isinstance(val, str):
        return val
    return _SECT_PARAM_CORRUPTION_RE.sub("&section=", val)


def _sanitize_http_url(val: Any) -> str | None:
    """Accept only http(s) URLs with a valid host, no whitespace/CRLF, up to 2048 characters."""
    if not val:
        return None
    clean = str(val).strip()
    if len(clean) > 2048 or any(ch in clean for ch in ("\r", "\n", "\t", " ")):
        return None
    parsed = urllib.parse.urlsplit(clean)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return clean
    return None


def normalize_desc_url(val: Any) -> str | None:
    """Sanitize an HTTP(S) description URL and repair `§ion=` / `%C2%A7ion=` corruption."""
    sanitized = _sanitize_http_url(val)
    return repair_desc_url_query(sanitized) if sanitized is not None else None


def _is_course_specific_desc_url(url: str | None) -> bool:
    """Return True when url points to a course-specific registration description page."""
    return bool(url and "coursedescription.asp" in url.lower())


def upsert_course_catalog(
    session: Session,
    course_code: str | None,
    payload: dict[str, Any],
    catalog_seen: set[str] | None = None,
    dry_run: bool = False,
) -> models.CourseCatalog | None:
    """Upsert bilingual university catalog description metadata keyed by course_code."""
    code = normalize_code(course_code)
    if not code or (catalog_seen is not None and code in catalog_seen) or not isinstance(payload, dict):
        return None

    en_url = _sanitize_http_url(payload.get("catalog_en_url") or payload.get("en_url"))
    tr_url = _sanitize_http_url(payload.get("catalog_tr_url") or payload.get("tr_url"))
    en_text = (payload.get("catalog_en_text") or payload.get("en_text") or "").strip() or None
    tr_text = (payload.get("catalog_tr_text") or payload.get("tr_text") or "").strip() or None
    canonical_text = (
        (payload.get("catalog_text") or payload.get("canonical_text") or "").strip()
        or "\n\n".join(t for t in (en_text, tr_text) if t)
        or None
    )
    content_hash = (payload.get("catalog_hash") or payload.get("content_hash") or "").strip() or None
    title = (payload.get("title") or payload.get("course_name") or "").strip() or None
    updated_at = payload.get("updated_at") or datetime.now(UTC).isoformat()

    if not any((en_text, tr_text, canonical_text, en_url, tr_url)):
        return None
    if dry_run:
        return None

    compact_code = normalize_code_compact(code)
    catalog = session.query(models.CourseCatalog).filter(models.CourseCatalog.course_code == code).first()
    if not catalog and compact_code:
        catalog = (
            session.query(models.CourseCatalog)
            .filter(func.upper(func.replace(models.CourseCatalog.course_code, " ", "")) == compact_code)
            .first()
        )
    cat_fields = {
        "title": title[:255] if title else None,
        "en_url": en_url,
        "tr_url": tr_url,
        "en_text": en_text,
        "tr_text": tr_text,
        "canonical_text": canonical_text,
        "content_hash": content_hash[:64] if content_hash else None,
        "updated_at": str(updated_at)[:50],
    }
    if not catalog:
        catalog = models.CourseCatalog(course_code=code, **cat_fields)
        session.add(catalog)
    else:
        for field, value in cat_fields.items():
            if value is not None:
                setattr(catalog, field, value)

    if catalog_seen is not None:
        catalog_seen.add(code)
    session.flush()
    return catalog


def _apply_course_updates(
    course: models.Course,
    updates: dict[str, Any],
    clear_fields: set[str] | None = None,
) -> None:
    """Apply non-None course attribute updates and explicit clears in place."""
    clears = clear_fields or set()
    for field, value in updates.items():
        if value is not None or field in clears:
            setattr(course, field, value)


def _extract_desc_url_update(val_payload: dict[str, Any]) -> tuple[str | None, bool]:
    """Resolve canonical desc_url from desc_url/description_link_url without clobbering non-empty fallback."""
    raw_primary = val_payload.get("desc_url")
    raw_fallback = val_payload.get("description_link_url")
    has_primary = isinstance(raw_primary, str) and bool(raw_primary.strip())
    has_fallback = isinstance(raw_fallback, str) and bool(raw_fallback.strip())
    if has_primary:
        return normalize_desc_url(raw_primary), False
    if has_fallback:
        return normalize_desc_url(raw_fallback), False
    chosen = raw_primary if raw_primary is not None else raw_fallback
    should_clear = raw_primary == "" or raw_fallback == ""
    return normalize_desc_url(chosen), should_clear


def _resolve_desc_url_field(
    val_payload: dict[str, Any],
    existing_course: models.Course | None,
) -> tuple[str | None, bool]:
    desc_val, should_clear = _extract_desc_url_update(val_payload)
    existing_desc = normalize_desc_url(getattr(existing_course, "desc_url", None))
    if (
        existing_desc
        and _is_course_specific_desc_url(existing_desc)
        and not should_clear
        and not _is_course_specific_desc_url(desc_val)
    ):
        return existing_desc, False
    return desc_val, should_clear


def _sanitize_syllabus_text(raw_text: Any) -> str | None:
    """Strip PostgreSQL-illegal NUL bytes and discard raw binary ZIP/PDF/OLE blobs."""
    if not isinstance(raw_text, str):
        return None
    if raw_text.startswith(("PK\x03\x04", "%PDF-", "\xd0\xcf\x11\xe0")):
        return None
    cleaned = raw_text.replace("\x00", "").strip()
    return cleaned or None


def _extract_enrichment_fields(
    val_payload: dict[str, Any],
    is_new: bool,
    existing_course: models.Course | None = None,
) -> tuple[dict[str, Any], set[str]]:
    """Extract course syllabus and description metadata without clobbering existing values on partial deltas."""
    fields: dict[str, Any] = {}
    clear_fields: set[str] = set()

    if "desc_url" in val_payload or "description_link_url" in val_payload:
        desc_val, should_clear = _resolve_desc_url_field(val_payload, existing_course)
        fields["desc_url"] = desc_val
        if should_clear:
            clear_fields.add("desc_url")

    if "syllabus_url" in val_payload:
        raw_syl = val_payload.get("syllabus_url")
        fields["syllabus_url"] = _sanitize_http_url(raw_syl)
        if raw_syl == "":
            clear_fields.add("syllabus_url")

    if "syllabus_hash" in val_payload:
        raw_hash = (val_payload.get("syllabus_hash") or "").strip()
        fields["syllabus_hash"] = raw_hash[:64] if raw_hash else None
        if raw_hash == "":
            clear_fields.add("syllabus_hash")

    if "syllabus_text" in val_payload:
        raw_text = val_payload.get("syllabus_text")
        fields["syllabus_text"] = _sanitize_syllabus_text(raw_text)
        if isinstance(raw_text, str) and raw_text.strip() == "":
            clear_fields.add("syllabus_text")

    has_syl_signal = any(k in val_payload for k in ("has_syllabus", "syllabus_url", "syllabus_hash", "syllabus_text"))
    if is_new or has_syl_signal:
        eff_url = fields["syllabus_url"] if "syllabus_url" in fields else getattr(existing_course, "syllabus_url", None)
        eff_hash = fields["syllabus_hash"] if "syllabus_hash" in fields else getattr(existing_course, "syllabus_hash", None)
        eff_text = fields["syllabus_text"] if "syllabus_text" in fields else getattr(existing_course, "syllabus_text", None)
        fields["has_syllabus"] = bool(val_payload.get("has_syllabus") or eff_url or eff_hash or eff_text)

    return fields, clear_fields


def _normalize_course_department(
    session: Session,
    dept_kisaadi: str | None,
    dept_cache: dict[str, str] | dict[str, models.Department] | None,
) -> str | None:
    """Validate and ensure course department exists, returning canonical code or None."""
    if not dept_kisaadi or not str(dept_kisaadi).strip():
        return None
    dept = ensure_department(session, str(dept_kisaadi).strip().upper(), dept_cache=dept_cache)
    return dept.kisaadi if dept else None


def _find_course_by_key(
    session: Session,
    term_id: str,
    dept_kisaadi: str | None,
    course_code: str,
    section: str | None,
    *,
    allow_null_dept_fallback: bool = False,
) -> models.Course | None:
    """Look up a course by 4-tuple (term, dept, code, section), with optional NULL-dept fallback."""
    if dept_kisaadi is not None:
        course = (
            session.query(models.Course)
            .filter(
                models.Course.term_id == term_id,
                models.Course.dept_kisaadi == dept_kisaadi,
                models.Course.course_code == course_code,
                models.Course.section == section,
            )
            .first()
        )
        if course is not None or not allow_null_dept_fallback:
            return course
    return (
        session.query(models.Course)
        .filter(
            models.Course.term_id == term_id,
            models.Course.dept_kisaadi.is_(None),
            models.Course.course_code == course_code,
            models.Course.section == section,
        )
        .first()
    )


def _upsert_course(
    session: Session,
    term_id: str,
    dept_kisaadi: str | None,
    course_code: str,
    section: str | None,
    val_payload: dict[str, Any],
    inst_cache: dict[str, int],
    room_cache: dict[str, int],
    dept_cache: dict[str, str] | dict[str, models.Department] | None = None,
    term_cache: set[str] | dict[str, Any] | None = None,
    dry_run: bool = False,
    catalog_seen: set[str] | None = None,
    allow_null_dept_fallback: bool = False,
) -> models.Course | None:
    """Upsert course, optional syllabus metadata, catalog description, and session slots."""
    val_payload = _sanitize_shifted_payload(val_payload)
    ensure_term(session, term_id, term_cache)
    normalized_dept = _normalize_course_department(session, dept_kisaadi, dept_cache)

    course = _find_course_by_key(
        session,
        term_id,
        normalized_dept,
        course_code,
        section,
        allow_null_dept_fallback=allow_null_dept_fallback,
    )

    is_new = course is None
    raw_inst = val_payload.get("instructor")
    fields: dict[str, Any] = {
        "dept_kisaadi": normalized_dept,
        "title": val_payload.get("course_name") or val_payload.get("title"),
        "instructor_id": ensure_instructor(session, raw_inst, inst_cache),
        "credits": clean_float(val_payload.get("credits")),
        "ects": clean_float(val_payload.get("ects")),
        "delivery_method": val_payload.get("delivery_method"),
    }
    enrichment_fields, clear_fields = _extract_enrichment_fields(
        val_payload, is_new=is_new, existing_course=course
    )
    if "instructor" in val_payload and (raw_inst is None or str(raw_inst).strip().upper() in ("", "TBA")):
        clear_fields.add("instructor_id")
    fields.update(enrichment_fields)

    if course is None:
        course = models.Course(term_id=term_id, course_code=course_code, section=section, **fields)
        if not dry_run:
            session.add(course)
    else:
        _apply_course_updates(course, fields, clear_fields=clear_fields)

    if not dry_run:
        session.flush()
        upsert_course_catalog(session, course_code, val_payload, catalog_seen=catalog_seen, dry_run=dry_run)

    if "slots" in val_payload:
        slots_payload = val_payload["slots"]
    elif "course_slots" in val_payload:
        slots_payload = val_payload["course_slots"]
    else:
        slots_payload = None
    if course and course.id:
        _sync_course_slots(
            session,
            course.id,
            slots_payload,
            room_cache,
            dry_run=dry_run,
            inst_cache=inst_cache,
            course_title=course.title,
        )

    return course


SUBJECT_PREFIX_TO_DEPT: dict[str, str] = {
    "FA": "LL",
    "EL": "LL",
    "CL": "LL",
    "AL": "LL",
    "LIT": "LL",
    "CRIT": "LL",
    "DRA": "LL",
    "HUM": "LL",
    "ESC": "ENV",
    "ADEX": "XMBA",
    "SFL": "YADYOK",
    "AE": "YADYOK",
    "GER": "YADYOK",
    "FR": "YADYOK",
    "SPA": "YADYOK",
    "ITA": "YADYOK",
    "RUS": "YADYOK",
    "ARA": "YADYOK",
    "PER": "YADYOK",
    "CHI": "YADYOK",
    "ARM": "YADYOK",
    "KUR": "YADYOK",
    "TK": "TKL",
    "TKF": "TKL",
    "TKR": "TKL",
}


def _resolve_dept_for_course(
    session: Session,
    raw_dept: str | None,
    course_code: str | None,
    term_id: str | None = None,
    section: str | None = None,
) -> str | None:
    if raw_dept and str(raw_dept).strip():
        cand = str(raw_dept).strip().upper()
        if not any(c.isdigit() for c in cand):
            return cand

    if not course_code:
        return None

    # Check if this course_code already has an authoritative dept_kisaadi in PostgreSQL
    existing = (
        session.query(models.Course.dept_kisaadi)
        .filter(
            models.Course.course_code == course_code,
            models.Course.dept_kisaadi.isnot(None),
        )
        .order_by(models.Course.term_id.desc())
        .first()
    )
    if existing and existing[0]:
        return str(existing[0]).strip().upper()

    match = re.match(r"^([A-Za-z]+)", course_code.strip())
    if match:
        prefix = match.group(1).upper()
        return SUBJECT_PREFIX_TO_DEPT.get(prefix, prefix)
    return None


_UPSERT_CHANGE_TYPES = frozenset({
    "added", "insert", "inserted", "create", "created",
    "modified", "update", "updated", "modify",
    "room_changed", "slots_changed", "instructor_changed", "syllabus_changed",
})
_REMOVE_CHANGE_TYPES = frozenset({"removed", "delete", "deleted", "remove", "drop", "dropped"})
_FLAT_COURSE_KEYS = (
    "course_name", "title", "instructor", "credits", "ects", "slots", "course_slots",
    "syllabus_url", "syllabus_hash", "desc_url", "description_link_url",
)


def _canonicalize_utc_timestamp(ts: str | datetime | None) -> str:
    """Canonicalize ISO-8601 timestamps to UTC `Z` form for deterministic deduplication."""
    if ts is None:
        dt = datetime.now(UTC)
        return dt.isoformat().replace("+00:00", "Z")
    if isinstance(ts, datetime):
        dt = ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)
        return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")
    raw = str(ts).strip()
    if not raw:
        return datetime.now(UTC).isoformat().replace("+00:00", "Z")
    iso_candidate = f"{raw[:-1]}+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        dt = datetime.fromisoformat(iso_candidate)
    except ValueError:
        return raw[:50]
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _record_course_change(
    session: Session,
    item: dict[str, Any],
    term_id: str,
    dept_kisaadi: str | None,
    course_code: str,
    section: str | None,
    timestamp: str,
) -> None:
    """Persist a CourseChange audit record for a delta event (idempotent on retry)."""
    raw_type = str(item.get("change_type") or "")[:32]
    canonical_ts = _canonicalize_utc_timestamp(timestamp)
    ts_variants = {canonical_ts}
    if canonical_ts.endswith("Z"):
        ts_variants.add(f"{canonical_ts[:-1]}+00:00")
    existing = (
        session.query(models.CourseChange.id)
        .filter(
            models.CourseChange.change_type == raw_type,
            models.CourseChange.term_id == term_id,
            models.CourseChange.dept_kisaadi == dept_kisaadi,
            models.CourseChange.course_code == course_code,
            models.CourseChange.section == section,
            models.CourseChange.timestamp.in_(ts_variants),
        )
        .first()
    )
    if existing is not None:
        return
    details = item.get("details")
    session.add(
        models.CourseChange(
            change_type=raw_type,
            term_id=term_id,
            dept_kisaadi=dept_kisaadi,
            course_code=course_code,
            section=section,
            timestamp=canonical_ts,
            old_value=json.dumps(item.get("old_value")) if item.get("old_value") else None,
            new_value=json.dumps(item.get("new_value")) if item.get("new_value") else None,
            details=str(details)[:4000] if details is not None else None,
        )
    )


def _extract_delta_payload(item: dict[str, Any]) -> dict[str, Any]:
    """Return nested `new_value` or flat delta item payload when present."""
    val_payload = item.get("new_value") or {}
    if not val_payload and any(k in item for k in _FLAT_COURSE_KEYS):
        return item
    return val_payload


def _apply_room_only_delta(
    session: Session,
    term_id: str,
    course_code: str,
    section: str | None,
    rooms_list: list[Any],
    room_cache: dict[str, int],
    touched_course_ids: set[int] | None,
    dry_run: bool,
    dept_kisaadi: str | None = None,
    allow_null_dept_fallback: bool = True,
) -> int | None:
    """Update existing CourseSlot room assignments from a `ROOM_CHANGED` delta payload."""
    if dept_kisaadi is not None:
        course = _find_course_by_key(
            session,
            term_id,
            dept_kisaadi,
            course_code,
            section,
            allow_null_dept_fallback=allow_null_dept_fallback,
        )
    else:
        course = session.query(models.Course).filter(
            models.Course.term_id == term_id,
            models.Course.course_code == course_code,
            models.Course.section == section,
        ).first()
    if not course:
        return None
    if not dry_run:
        ordered_slots = sorted(
            course.slots,
            key=lambda s: (
                s.slot_order if s.slot_order is not None else 0,
                s.id or 0,
            ),
        )
        if len(rooms_list) != len(ordered_slots):
            logger.warning(
                "Skipping legacy positional ROOM_CHANGED for %s %s.%s: %d rooms != %d slots",
                term_id,
                course_code,
                section,
                len(rooms_list),
                len(ordered_slots),
            )
            return None
        for slot, raw_room in zip(ordered_slots, rooms_list):
            slot.room_id = ensure_room(session, str(raw_room) if raw_room is not None else None, room_cache)
        session.flush()
    if touched_course_ids is not None:
        touched_course_ids.add(course.id)
    return course.id


def _update_course_desc_urls(
    courses: list[models.Course],
    section: str | None,
    val_payload: dict[str, Any],
) -> None:
    if "description_link_url" not in val_payload and "desc_url" not in val_payload:
        return
    incoming_desc = normalize_desc_url(val_payload.get("desc_url"))
    incoming_link = normalize_desc_url(val_payload.get("description_link_url"))
    candidate_url = incoming_desc or incoming_link
    for c in courses:
        if section is not None and c.section != section:
            continue
        existing_url = normalize_desc_url(c.desc_url)
        if existing_url != c.desc_url:
            c.desc_url = existing_url
        if candidate_url is None:
            continue
        if _is_course_specific_desc_url(existing_url) and not _is_course_specific_desc_url(candidate_url):
            continue
        if existing_url and incoming_desc is None and incoming_link is not None:
            continue
        c.desc_url = candidate_url


def _apply_description_delta(
    session: Session,
    term_id: str,
    course_code: str,
    section: str | None,
    val_payload: dict[str, Any],
    catalog_fetcher: Callable[[str], dict[str, Any] | None] | None,
    touched_course_ids: set[int] | None,
    dry_run: bool,
) -> int | None:
    """Update course description link and `CourseCatalog` entry on `DESCRIPTION_CHANGED`."""
    courses = session.query(models.Course).filter(
        models.Course.term_id == term_id,
        models.Course.course_code == course_code,
    ).all()
    if not dry_run:
        _update_course_desc_urls(courses, section, val_payload)
        has_inline_cat = any(
            val_payload.get(k) for k in ("en_text", "tr_text", "canonical_text", "catalog_text", "catalog_en_text", "catalog_tr_text")
        )
        cat_payload = dict(val_payload)
        if not has_inline_cat and catalog_fetcher is not None:
            try:
                fetched = catalog_fetcher(course_code)
                if isinstance(fetched, dict):
                    cat_payload = {**cat_payload, **fetched}
            except Exception as e:
                logger.warning("Catalog fetch failed for %s: %s", course_code, e)
        upsert_course_catalog(session, course_code, cat_payload, dry_run=False)
        session.flush()

    if touched_course_ids is not None:
        for c in courses:
            touched_course_ids.add(c.id)
    return courses[0].id if courses else None


def _remove_course_from_delta(
    session: Session,
    term_id: str,
    course_code: str,
    section: str | None,
    deleted_course_ids: set[int] | None,
    dry_run: bool,
    dept_kisaadi: str | None = None,
    allow_null_dept_fallback: bool = True,
) -> int | None:
    """Delete a removed course section from PostgreSQL and queue post-commit Meilisearch cleanup."""
    if dept_kisaadi is not None:
        course = _find_course_by_key(
            session,
            term_id,
            dept_kisaadi,
            course_code,
            section,
            allow_null_dept_fallback=allow_null_dept_fallback,
        )
    else:
        course = session.query(models.Course).filter(
            models.Course.term_id == term_id,
            models.Course.course_code == course_code,
            models.Course.section == section,
        ).first()
    if not course or dry_run:
        return None
    course_id = course.id
    session.query(models.CourseSlot).filter(models.CourseSlot.course_id == course_id).delete(
        synchronize_session="fetch"
    )
    session.expire(course, ["slots"])
    session.delete(course)
    session.flush()
    if deleted_course_ids is not None:
        deleted_course_ids.add(course_id)
    return course_id


def _is_room_only_delta(change_type: str, val_payload: dict[str, Any]) -> bool:
    return (
        change_type == "room_changed"
        and "slots" not in val_payload
        and "course_slots" not in val_payload
        and isinstance(val_payload.get("rooms"), list)
    )


def _extract_meili_task_uid(task: Any) -> int | None:
    """Extract an integer Meilisearch task UID from a TaskInfo or dict, ignoring mock objects."""
    if task is None:
        return None
    if isinstance(task, dict):
        uid = task.get("taskUid") if task.get("taskUid") is not None else task.get("task_uid")
    else:
        uid = getattr(task, "task_uid", None)
    if isinstance(uid, int) and not isinstance(uid, bool):
        return uid
    return None


def wait_meili_tasks(client: Any, tasks: Any, timeout_in_ms: int = 30000) -> list[Any]:
    """Await every queued Meilisearch task UID and raise RuntimeError if any task fails."""
    if client is None or tasks is None:
        return []
    wait_fn = getattr(client, "wait_for_task", None)
    if not callable(wait_fn):
        inner_client = getattr(client, "client", None)
        wait_fn = getattr(inner_client, "wait_for_task", None)
    if not callable(wait_fn):
        return []

    task_list = list(tasks) if isinstance(tasks, (list, tuple, set)) else [tasks]
    results: list[Any] = []
    for task in task_list:
        task_uid = _extract_meili_task_uid(task)
        if task_uid is None:
            continue
        res = wait_fn(task_uid, timeout_in_ms=timeout_in_ms)
        status = res.get("status") if isinstance(res, dict) else getattr(res, "status", None)
        if status == "failed":
            err = res.get("error") if isinstance(res, dict) else getattr(res, "error", None)
            raise RuntimeError(f"Meilisearch task {task_uid} failed: {err}")
        results.append(res)
    return results


def _handle_course_removal_delta(
    session: Session,
    term_id: str,
    course_code: str,
    section: str | None,
    touched_course_ids: set[int] | None,
    deleted_course_ids: set[int] | None,
    meili_index: Any,
    dry_run: bool,
    dept_kisaadi: str | None = None,
    allow_null_dept_fallback: bool = True,
) -> None:
    removed_id = _remove_course_from_delta(
        session,
        term_id,
        course_code,
        section,
        deleted_course_ids,
        dry_run,
        dept_kisaadi=dept_kisaadi,
        allow_null_dept_fallback=allow_null_dept_fallback,
    )
    if removed_id is None:
        return
    if touched_course_ids is not None:
        touched_course_ids.discard(removed_id)
    if deleted_course_ids is None and meili_index:
        try:
            task = meili_index.delete_document(removed_id)
            wait_meili_tasks(meili_index, [task])
        except Exception as e:
            logger.warning("Meilisearch delete error for course %s: %s", removed_id, e)


def _resolve_delta_caches(
    session: Session,
    inst_cache: dict[str, int] | None,
    room_cache: dict[str, int] | None,
    dept_cache: dict[str, str] | dict[str, models.Department] | None,
    term_cache: set[str] | dict[str, Any] | None,
) -> tuple[dict[str, int], dict[str, int], dict[str, str] | dict[str, models.Department], set[str] | dict[str, Any]]:
    return (
        inst_cache if inst_cache is not None else {i.full_name: i.id for i in session.query(models.Instructor).all()},
        room_cache if room_cache is not None else {r.name: r.id for r in session.query(models.Room).all()},
        dept_cache if dept_cache is not None else {d.kisaadi: d for d in session.query(models.Department).all()},
        term_cache if term_cache is not None else {t.id: t for t in session.query(models.Term).all()},
    )


def _enrich_syllabus_payload(
    val_payload: dict[str, Any],
    term_id: str,
    course_code: str,
    section: str | None,
    syllabus_fetcher: Callable[[str, str, str | None], str | None] | None,
) -> dict[str, Any]:
    if syllabus_fetcher is None or (val_payload.get("syllabus_text") or "").strip():
        return val_payload
    try:
        fetched_text = syllabus_fetcher(term_id, course_code, section)
    except Exception as exc:
        logger.warning("Syllabus fetch failed for %s %s.%s: %s", term_id, course_code, section, exc)
        return val_payload
    if isinstance(fetched_text, str) and fetched_text.strip():
        return {**val_payload, "syllabus_text": fetched_text.strip()}
    return val_payload


def apply_delta_event(
    session: Session,
    item: dict[str, Any],
    inst_cache: dict[str, int] | None = None,
    room_cache: dict[str, int] | None = None,
    dept_cache: dict[str, str] | dict[str, models.Department] | None = None,
    term_cache: set[str] | dict[str, Any] | None = None,
    touched_course_ids: set[int] | None = None,
    meili_index=None,
    dry_run: bool = False,
    catalog_fetcher: Callable[[str], dict[str, Any] | None] | None = None,
    deleted_course_ids: set[int] | None = None,
    syllabus_fetcher: Callable[[str, str, str | None], str | None] | None = None,
) -> int | None:
    """Apply a discrete course delta event to PostgreSQL."""
    raw_change_type = item.get("change_type")
    term_id = item.get("term")
    course_code = normalize_code(item.get("course_code"))
    if not raw_change_type or not term_id or not course_code:
        return None

    section = normalize_section(item.get("section"))
    raw_dept = item.get("department")
    dept_omitted = not (raw_dept and str(raw_dept).strip())
    dept_kisaadi = _resolve_dept_for_course(
        session, raw_dept, course_code, term_id=term_id, section=section
    )
    timestamp = item.get("timestamp") or datetime.now(UTC).isoformat()
    inst_cache, room_cache, dept_cache, term_cache = _resolve_delta_caches(
        session, inst_cache, room_cache, dept_cache, term_cache
    )

    if not dry_run:
        _record_course_change(session, item, term_id, dept_kisaadi, course_code, section, timestamp)

    change_type = str(raw_change_type).strip().lower()
    val_payload = _extract_delta_payload(item)
    if _is_room_only_delta(change_type, val_payload):
        return _apply_room_only_delta(
            session,
            term_id,
            course_code,
            section,
            val_payload["rooms"],
            room_cache,
            touched_course_ids,
            dry_run,
            dept_kisaadi=dept_kisaadi,
            allow_null_dept_fallback=dept_omitted,
        )
    if change_type == "description_changed":
        return _apply_description_delta(
            session, term_id, course_code, section, val_payload, catalog_fetcher, touched_course_ids, dry_run
        )
    if change_type in _UPSERT_CHANGE_TYPES:
        if change_type == "syllabus_changed":
            val_payload = _enrich_syllabus_payload(val_payload, term_id, course_code, section, syllabus_fetcher)
        course = _upsert_course(
            session=session,
            term_id=term_id,
            dept_kisaadi=dept_kisaadi,
            course_code=course_code,
            section=section,
            val_payload=val_payload,
            inst_cache=inst_cache,
            room_cache=room_cache,
            dept_cache=dept_cache,
            term_cache=term_cache,
            dry_run=dry_run,
            allow_null_dept_fallback=dept_omitted,
        )
        if course and course.id:
            if touched_course_ids is not None:
                touched_course_ids.add(course.id)
            return course.id
    elif change_type in _REMOVE_CHANGE_TYPES:
        _handle_course_removal_delta(
            session,
            term_id,
            course_code,
            section,
            touched_course_ids,
            deleted_course_ids,
            meili_index,
            dry_run,
            dept_kisaadi=dept_kisaadi,
            allow_null_dept_fallback=dept_omitted,
        )

    return None


def _load_catalog_text_map(courses: list[models.Course]) -> dict[str, str]:
    """Batch-load truncated catalog texts for courses attached to an active SQLAlchemy Session."""
    if not courses:
        return {}
    try:
        session = object_session(courses[0])
        if session is None:
            return {}
        compact_codes = list({
            cc for c in courses if (cc := normalize_code_compact(getattr(c, "course_code", None)))
        })
        if not compact_codes:
            return {}
        rows = (
            session.query(models.CourseCatalog.course_code, models.CourseCatalog.canonical_text)
            .filter(func.upper(func.replace(models.CourseCatalog.course_code, " ", "")).in_(compact_codes))
            .all()
        )
        by_compact = {
            cc: (text_val or "")[:4000]
            for code, text_val in rows
            if (cc := normalize_code_compact(code))
        }
        return {
            c.course_code: by_compact[cc]
            for c in courses
            if getattr(c, "course_code", None) and (cc := normalize_code_compact(c.course_code)) in by_compact
        }
    except Exception:
        return {}


def _build_meili_document(c: models.Course, catalog_map: dict[str, str]) -> dict[str, Any]:
    """Format a Course ORM entity into a Meilisearch search document."""
    ordered_slots = sorted(
        c.slots,
        key=lambda s: (getattr(s, "slot_order", 0) or 0, getattr(s, "id", 0) or 0),
    )
    slots_data = [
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
    ]
    dept_code = (
        c.dept_kisaadi.upper()
        if c.dept_kisaadi
        else (c.course_code.split()[0].upper() if c.course_code else None)
    )
    return {
        "id": c.id,
        "term": c.term_id,
        "course_code": c.course_code,
        "section": c.section or "01",
        "title": c.title or "",
        "dept_code": dept_code,
        "department": c.department.bolum if c.department else c.dept_kisaadi,
        "instructor": c.instructor.full_name if c.instructor else "TBA",
        "instructor_id": c.instructor_id,
        "credits": c.credits,
        "ects": c.ects,
        "delivery_method": c.delivery_method or "",
        "has_syllabus": bool(getattr(c, "has_syllabus", False)),
        "syllabus_snippet": (getattr(c, "syllabus_text", None) or "")[:2000],
        "catalog_text": (
            catalog_map.get(c.course_code)
            or catalog_map.get(normalize_code_compact(c.course_code) or "", "")
        ),
        "slots": slots_data,
    }


def sync_meili_documents(
    meili_index,
    courses: list[models.Course],
    chunk_size: int = 1000,
    timeout_in_ms: int = 30000,
):
    """Serialize courses to Meilisearch search documents, push in batches, and await all tasks."""
    if not meili_index or not courses:
        return
    catalog_map = _load_catalog_text_map(courses)
    documents = [_build_meili_document(c, catalog_map) for c in courses]
    queued_tasks: list[Any] = []

    for i in range(0, len(documents), chunk_size):
        chunk = documents[i:i + chunk_size]
        task = meili_index.add_documents(chunk, primary_key="id")
        queued_tasks.append(task)
        logger.info("Queued %d document(s) to Meilisearch index", len(chunk))

    wait_meili_tasks(meili_index, queued_tasks, timeout_in_ms=timeout_in_ms)


_MEILI_PENDING_FEED = "meili_pending"


def _parse_meili_pending(raw_cursor: str | None) -> tuple[set[int], set[int]]:
    if not raw_cursor:
        return set(), set()
    try:
        parsed = json.loads(raw_cursor)
    except (ValueError, TypeError):
        return set(), set()
    if not isinstance(parsed, dict):
        return set(), set()
    upserts = {int(x) for x in parsed.get("upsert", []) if isinstance(x, int) and not isinstance(x, bool)}
    deletes = {int(x) for x in parsed.get("delete", []) if isinstance(x, int) and not isinstance(x, bool)}
    return upserts, deletes


def enqueue_meili_pending(
    session: Session,
    upsert_ids: set[int] | list[int] | tuple[int, ...] = (),
    delete_ids: set[int] | list[int] | tuple[int, ...] = (),
) -> None:
    """Persist pending Meilisearch upsert/delete course IDs durably in SyncState."""
    up_in = {int(x) for x in upsert_ids}
    del_in = {int(x) for x in delete_ids}
    if not up_in and not del_in:
        return
    state = session.query(models.SyncState).filter(models.SyncState.feed_name == _MEILI_PENDING_FEED).first()
    cur_up, cur_del = _parse_meili_pending(state.last_cursor if state else None)
    merged_up = (cur_up | up_in) - del_in
    merged_del = (cur_del | del_in) - up_in
    payload = json.dumps({"upsert": sorted(merged_up), "delete": sorted(merged_del)})
    if not state:
        session.add(models.SyncState(feed_name=_MEILI_PENDING_FEED, last_cursor=payload))
    else:
        state.last_cursor = payload
    session.commit()


def _sync_course_ids_to_meili(session: Session, meili_index: Any, course_ids: set[int]) -> None:
    if not course_ids:
        return
    ids = sorted(course_ids)
    for i in range(0, len(ids), 500):
        batch_ids = ids[i : i + 500]
        courses = (
            session.query(models.Course)
            .options(
                joinedload(models.Course.term),
                joinedload(models.Course.department),
                joinedload(models.Course.instructor),
                selectinload(models.Course.slots).joinedload(models.CourseSlot.room),
            )
            .filter(models.Course.id.in_(batch_ids))
            .all()
        )
        sync_meili_documents(meili_index, courses)


def drain_meili_pending(session: Session, meili_index: Any, dry_run: bool = False) -> tuple[int, int]:
    """Drain previously failed Meilisearch operations queued in SyncState('meili_pending')."""
    if dry_run or not meili_index:
        return 0, 0
    state = session.query(models.SyncState).filter(models.SyncState.feed_name == _MEILI_PENDING_FEED).first()
    upserts, deletes = _parse_meili_pending(state.last_cursor if state else None)
    if not upserts and not deletes:
        return 0, 0

    try:
        if deletes:
            delete_tasks = [meili_index.delete_document(cid) for cid in sorted(deletes)]
            wait_meili_tasks(meili_index, delete_tasks)
        if upserts:
            _sync_course_ids_to_meili(session, meili_index, upserts)
    except Exception as exc:
        logger.warning("Failed to drain meili_pending (%d upserts, %d deletes): %s", len(upserts), len(deletes), exc)
        return 0, 0

    if state is not None:
        state.last_cursor = json.dumps({"upsert": [], "delete": []})
        session.commit()
    return len(upserts), len(deletes)


def apply_deltas_batch(
    session: Session,
    deltas: list[dict[str, Any]],
    meili_index=None,
    dry_run: bool = False,
    catalog_fetcher: Callable[[str], dict[str, Any] | None] | None = None,
    syllabus_fetcher: Callable[[str, str, str | None], str | None] | None = None,
) -> list[int]:
    """Apply a batch of delta events in a single transaction with savepoint cache isolation."""
    touched_ids: set[int] = set()
    deleted_ids: set[int] = set()
    inst_cache = {i.full_name: i.id for i in session.query(models.Instructor).all()}
    room_cache = {r.name: r.id for r in session.query(models.Room).all()}
    dept_cache = {d.kisaadi: d for d in session.query(models.Department).all()}
    term_cache = {t.id: t for t in session.query(models.Term).all()}

    for item in deltas:
        snap_inst = dict(inst_cache)
        snap_room = dict(room_cache)
        snap_dept = dict(dept_cache)
        snap_term = dict(term_cache)
        try:
            with session.begin_nested():
                apply_delta_event(
                    session=session,
                    item=item,
                    inst_cache=inst_cache,
                    room_cache=room_cache,
                    dept_cache=dept_cache,
                    term_cache=term_cache,
                    touched_course_ids=touched_ids,
                    meili_index=None,
                    dry_run=dry_run,
                    catalog_fetcher=catalog_fetcher,
                    deleted_course_ids=deleted_ids,
                    syllabus_fetcher=syllabus_fetcher,
                )
        except Exception as e:
            inst_cache.clear(); inst_cache.update(snap_inst)
            room_cache.clear(); room_cache.update(snap_room)
            dept_cache.clear(); dept_cache.update(snap_dept)
            term_cache.clear(); term_cache.update(snap_term)
            logger.warning("Error applying delta item %s: %s", item, e)

    if not dry_run:
        session.commit()
        if touched_ids or deleted_ids:
            if not meili_index:
                enqueue_meili_pending(session, upsert_ids=touched_ids, delete_ids=deleted_ids)
            else:
                try:
                    if deleted_ids:
                        delete_tasks = [meili_index.delete_document(cid) for cid in sorted(deleted_ids)]
                        wait_meili_tasks(meili_index, delete_tasks)
                    if touched_ids:
                        _sync_course_ids_to_meili(session, meili_index, touched_ids)
                except Exception as exc:
                    logger.warning("Meilisearch sync failed after PG commit; queuing meili_pending: %s", exc)
                    enqueue_meili_pending(session, upsert_ids=touched_ids, delete_ids=deleted_ids)

    return list(touched_ids)


def _upsert_sync_state(session: Session, feed_name: str, cursor_val: str) -> None:
    state = session.query(models.SyncState).filter(models.SyncState.feed_name == feed_name).first()
    if not state:
        session.add(models.SyncState(feed_name=feed_name, last_cursor=cursor_val))
    else:
        state.last_cursor = cursor_val


def build_upstream_run_meta_json(summary: dict[str, Any]) -> str:
    """Serialize upstream run summary metadata to canonical JSON for SyncState('upstream_run_meta')."""
    meta = {
        "run_id": summary.get("run_id"),
        "term": summary.get("term"),
        "status": summary.get("status"),
        "total_courses": clean_int(summary.get("total_courses")),
        "completed_departments": clean_int(summary.get("completed_departments")),
        "total_departments": clean_int(summary.get("total_departments")),
        "changes_detected": clean_int(summary.get("changes_detected")),
        "started_at": summary.get("started_at"),
        "completed_at": summary.get("completed_at"),
        "error_message": summary.get("error_message"),
    }
    return json.dumps(meta)


def record_scrape_summary(session: Session, summary: dict[str, Any], dry_run: bool = False) -> None:
    """Record an upstream scrape completion summary against upstream_run and upstream_run_meta."""
    completed_at = summary.get("completed_at") or summary.get("started_at") or datetime.now(UTC).isoformat()
    if not dry_run:
        _upsert_sync_state(session, "upstream_run", str(completed_at))
        _upsert_sync_state(session, "upstream_run_meta", build_upstream_run_meta_json(summary))
        session.commit()
