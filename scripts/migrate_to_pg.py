import math
import os
import sqlite3
import sys

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _pathutil import ROOT_DIR, SCRIPT_DIR, add_import_paths

add_import_paths()

from app.database import Base
from app.models import Course, CourseSlot, Department, Instructor, Room, SyncState, Term
from app.sync import clean_int, normalize_session_type

load_dotenv()

_HISTORICAL_SEED_FEED = "historical_seed_v1"
_LEGACY_FULL_COURSE_THRESHOLD = 10000
_BATCH_SIZE = 2000


def find_data_file(filename: str) -> str:
    candidates = [
        os.path.join(os.getcwd(), filename),
        os.path.join(ROOT_DIR, filename),
        os.path.join(SCRIPT_DIR, filename),
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    raise FileNotFoundError(f"{filename} not found in any of: {candidates}")


def clean_value(value):
    return None if pd.isna(value) else value


def clean_string(value):
    if pd.isna(value):
        return None
    cleaned = str(value).strip()
    return cleaned or None


def clean_float(val) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        if pd.isna(val):
            return None
    except TypeError:
        pass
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


def _already_migrated(engine) -> bool:
    inspector = inspect(engine)
    if not inspector.has_table("courses"):
        return False
    try:
        with engine.connect() as conn:
            if inspector.has_table("sync_state"):
                seed_cursor = conn.execute(
                    text("SELECT last_cursor FROM sync_state WHERE feed_name = :feed_name"),
                    {"feed_name": _HISTORICAL_SEED_FEED},
                ).scalar()
                if seed_cursor == "completed":
                    print("Historical seed already marked completed. Skipping SQLite migration.")
                    return True
            res = conn.execute(text("SELECT COUNT(*) FROM courses")).scalar() or 0
            if res > _LEGACY_FULL_COURSE_THRESHOLD:
                print("PostgreSQL already contains full migrated course data. Skipping SQLite migration.")
                return True
    except Exception as e:
        print(f"Error checking course table status (table may be corrupted): {e}. Proceeding with migration.")
    return False


def _sync_pg_sequences(session) -> None:
    if session.get_bind().dialect.name != "postgresql":
        return
    for table in ("courses", "course_slots", "instructors", "rooms"):
        session.execute(
            text(
                f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), "
                f"COALESCE((SELECT MAX(id) FROM {table}), 1), "
                f"(SELECT EXISTS (SELECT 1 FROM {table})))"
            )
        )


def _migrate_terms(session, sqlite_conn) -> None:
    print("Migrating Terms...")
    courses_raw = pd.read_sql_query("SELECT DISTINCT term FROM courses", sqlite_conn)
    for term_id in courses_raw["term"]:
        if term_id and ("-" in term_id or "/" in term_id):
            parts = term_id.rsplit("-", 1) if "-" in term_id else term_id.rsplit("/", 1)
            year = parts[0]
            sem = clean_int(parts[1]) if len(parts) > 1 else 1
            session.merge(Term(id=term_id, academic_year=year, semester_num=sem or 1))
    session.commit()


_IGNORED_INSTRUCTORS = frozenset({"STAFF", "STAFF STAFF", "TBA", "OFFERED", "NONE"})
_IGNORED_ROOMS = frozenset({"N/A", "TBA", "NONE"})


def _clean_instructor_name(value) -> str | None:
    name = clean_string(value)
    if not name or name.upper() in _IGNORED_INSTRUCTORS:
        return None
    return name


def _clean_room_name(value) -> str | None:
    name = clean_string(value)
    if not name or name.upper() in _IGNORED_ROOMS:
        return None
    return name


def _migrate_instructors_and_rooms(session, sqlite_conn) -> None:
    print("Migrating Instructors...")
    all_inst = pd.read_sql_query("SELECT DISTINCT instructor FROM courses", sqlite_conn)
    inst_set = {name for raw in all_inst["instructor"].dropna().unique() if (name := _clean_instructor_name(raw))}
    all_inst_slots = pd.read_sql_query("SELECT DISTINCT instructor FROM course_slots", sqlite_conn)
    inst_set.update(name for raw in all_inst_slots["instructor"].dropna().unique() if (name := _clean_instructor_name(raw)))
    existing_insts = {name for (name,) in session.query(Instructor.full_name).all()}
    for name in sorted(inst_set - existing_insts):
        session.add(Instructor(full_name=name))
    session.commit()

    print("Migrating Rooms...")
    all_rooms = pd.read_sql_query("SELECT DISTINCT room FROM course_slots", sqlite_conn)
    clean_rooms = {name for raw in all_rooms["room"].dropna().unique() if (name := _clean_room_name(raw))}
    existing_rooms = {name for (name,) in session.query(Room.name).all()}
    for name in sorted(clean_rooms - existing_rooms):
        session.add(Room(name=name))
    session.commit()
    _sync_pg_sequences(session)
    session.commit()


def _prepare_course_records(courses_df, inst_map: dict[str, int], existing_keys: set, *, omit_id: bool):
    course_records = []
    seen_course_keys: set[tuple[str | None, str | None, str, str | None]] = set()
    kept_course_titles: dict[int, str | None] = {}
    key_to_sqlite_id: dict[tuple[str | None, str | None, str, str | None], int] = {}

    for _, row in courses_df.iterrows():
        course_code = clean_string(row["course_code"])
        if not course_code:
            continue
        term_id = clean_string(row["term"])
        dept_kisaadi = clean_string(row["department"])
        section = clean_string(row["section"])
        dedup_key = (term_id, dept_kisaadi, course_code, section)
        if dedup_key in seen_course_keys or dedup_key in existing_keys:
            continue
        seen_course_keys.add(dedup_key)
        sqlite_id = int(row["id"])
        course_title = clean_value(row["course_name"])
        kept_course_titles[sqlite_id] = course_title
        key_to_sqlite_id[dedup_key] = sqlite_id
        inst_name = _clean_instructor_name(row["instructor"])
        rec = {
            "term_id": term_id,
            "dept_kisaadi": dept_kisaadi,
            "course_code": course_code,
            "section": section,
            "title": course_title,
            "instructor_id": inst_map.get(inst_name) if inst_name else None,
            "credits": clean_float(row["credits"]),
            "ects": clean_float(row["ects"]),
            "delivery_method": clean_value(row["delivery_method"]),
        }
        if not omit_id:
            rec["id"] = sqlite_id
        course_records.append(rec)
    return course_records, kept_course_titles, key_to_sqlite_id


def _insert_courses_and_map_ids(session, course_records, key_to_sqlite_id, *, omit_id: bool) -> dict[int, int]:
    if not course_records:
        return {}
    if not omit_id:
        session.bulk_insert_mappings(Course, course_records)
        session.flush()
        return {sq_id: sq_id for sq_id in key_to_sqlite_id.values()}

    sqlite_to_target_id: dict[int, int] = {}
    is_pg = session.get_bind().dialect.name == "postgresql"
    for offset in range(0, len(course_records), _BATCH_SIZE):
        batch = course_records[offset : offset + _BATCH_SIZE]
        if is_pg:
            stmt = (
                pg_insert(Course)
                .values(batch)
                .on_conflict_do_nothing(constraint="uq_courses_term_dept_code_section")
                .returning(Course.id, Course.term_id, Course.dept_kisaadi, Course.course_code, Course.section)
            )
            for new_id, t_id, d_code, c_code, sec in session.execute(stmt):
                sq_id = key_to_sqlite_id.get((t_id, d_code, c_code, sec))
                if sq_id is not None:
                    sqlite_to_target_id[sq_id] = new_id
        else:
            session.bulk_insert_mappings(Course, batch)
            session.flush()

    if not is_pg:
        for target_id, t_id, d_code, c_code, sec in session.query(
            Course.id, Course.term_id, Course.dept_kisaadi, Course.course_code, Course.section
        ).all():
            sq_id = key_to_sqlite_id.get((t_id, d_code, c_code, sec))
            if sq_id is not None:
                sqlite_to_target_id[sq_id] = target_id
    return sqlite_to_target_id


def _migrate_courses_and_slots(session, sqlite_conn) -> None:
    print("Migrating Courses (this may take a moment)...")
    courses_df = pd.read_sql_query("SELECT * FROM courses ORDER BY id ASC", sqlite_conn)
    inst_map = {i.full_name: i.id for i in session.query(Instructor).all()}
    courses_df["course_code"] = (
        courses_df["course_code"].fillna("").astype(str).str.replace(r"\s+", " ", regex=True).str.strip().str.upper()
    )
    existing_keys = set(
        session.query(Course.term_id, Course.dept_kisaadi, Course.course_code, Course.section).all()
    )
    omit_id = len(existing_keys) > 0

    course_records, kept_course_titles, key_to_sqlite_id = _prepare_course_records(
        courses_df, inst_map, existing_keys, omit_id=omit_id
    )
    sqlite_to_target_id = _insert_courses_and_map_ids(
        session, course_records, key_to_sqlite_id, omit_id=omit_id
    )
    _sync_pg_sequences(session)
    session.commit()

    print("Migrating Course Slots...")
    slots_df = pd.read_sql_query("SELECT * FROM course_slots ORDER BY course_id ASC, id ASC", sqlite_conn)
    room_map = {r.name: r.id for r in session.query(Room).all()}
    slot_counters: dict[int, int] = {}
    slot_records = []
    for _, row in slots_df.iterrows():
        sqlite_course_id = int(row["course_id"])
        target_course_id = sqlite_to_target_id.get(sqlite_course_id)
        if target_course_id is None:
            continue
        room_name = _clean_room_name(row["room"])
        slot_title = clean_value(row["slot_title"])
        slot_inst_name = _clean_instructor_name(row["instructor"]) if "instructor" in row else None
        order_idx = slot_counters.get(target_course_id, 0)
        slot_counters[target_course_id] = order_idx + 1
        slot_records.append(
            {
                "course_id": target_course_id,
                "day_code": clean_string(row["day"]),
                "slot_hour": clean_int(row["hour"]),
                "slot_title": slot_title,
                "session_type": normalize_session_type(None, slot_title, kept_course_titles[sqlite_course_id]),
                "slot_order": order_idx,
                "room_id": room_map.get(room_name) if room_name else None,
                "instructor_id": inst_map.get(slot_inst_name) if slot_inst_name else None,
            }
        )
    if slot_records:
        session.bulk_insert_mappings(CourseSlot, slot_records)
    _sync_pg_sequences(session)
    session.commit()


def _mark_historical_seed_completed(session) -> None:
    seed_state = session.get(SyncState, _HISTORICAL_SEED_FEED)
    if seed_state is None:
        session.add(SyncState(feed_name=_HISTORICAL_SEED_FEED, last_cursor="completed"))
    else:
        seed_state.last_cursor = "completed"
    session.commit()


def migrate():
    print("Starting migration from SQLite to PostgreSQL...")
    pg_url = os.getenv("DATABASE_URL")
    if not pg_url:
        raise RuntimeError("DATABASE_URL must be set.")
    engine = create_engine(pg_url)
    try:
        if _already_migrated(engine):
            return

        if engine.dialect.name == "sqlite":
            print("Creating tables in standalone SQLite if not exist...")
            Base.metadata.create_all(engine)
        else:
            insp = inspect(engine)
            if not insp.has_table("alembic_version") or not insp.has_table("courses"):
                raise RuntimeError(
                    "PostgreSQL schema not initialized (alembic_version missing); run scripts/init_all.py first."
                )

        sqlite_conn = sqlite3.connect(find_data_file("schedules.db"))
        session_factory = sessionmaker(bind=engine)
        session = session_factory()
        try:
            print("Migrating Departments...")
            depts_df = pd.read_csv(find_data_file("departments.csv")).drop_duplicates(subset=["kisaadi"], keep="first")
            for _, row in depts_df.iterrows():
                session.merge(Department(kisaadi=row["kisaadi"], bolum=row["bolum"]))
            session.commit()

            _migrate_terms(session, sqlite_conn)
            _migrate_instructors_and_rooms(session, sqlite_conn)
            _migrate_courses_and_slots(session, sqlite_conn)
            _mark_historical_seed_completed(session)
            print("Migration completed successfully!")
        finally:
            session.close()
            sqlite_conn.close()
    finally:
        engine.dispose()


if __name__ == "__main__":
    migrate()
