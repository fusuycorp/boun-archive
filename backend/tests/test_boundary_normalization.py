from unittest.mock import MagicMock

import pytest
from app import models
from app.database import Base, get_db
from app.main import app
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from scripts.sync_from_scraper import ScraperClient, _apply_delta_event, _upsert_course, sync_quota_feed


@pytest.fixture
def isolated_boundary_env():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    with TestingSession() as db:
        term = models.Term(id="2026/2027-1", academic_year="2026/2027", semester_num=1)
        dept = models.Department(kisaadi="MIS", bolum="MANAGEMENT INFORMATION SYSTEMS")
        inst = models.Instructor(id=1, full_name="Birgül Kutlu")
        room = models.Room(id=1, name="NH 101", building="New Hall", capacity=100)
        course = models.Course(
            id=1,
            term_id="2026/2027-1",
            dept_kisaadi="MIS",
            course_code="MIS 101",
            section="01",
            title="INTRODUCTION TO MANAGEMENT INFORMATION SYSTEMS",
            instructor_id=1,
            credits=3,
            ects=5,
            delivery_method="In-person"
        )
        slot = models.CourseSlot(
            course_id=1,
            day_code="M",
            slot_hour=2,
            slot_title="INTRO TO MIS",
            room_id=1
        )
        db.add_all([term, dept, inst, room, course, slot])
        db.commit()

    db_session = TestingSession()

    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    client = TestClient(app)

    yield {"client": client, "db": db_session}

    app.dependency_overrides.clear()
    db_session.close()
    Base.metadata.drop_all(bind=engine)


def test_department_endpoint_case_insensitivity(isolated_boundary_env):
    client = isolated_boundary_env["client"]

    # Lowercase 'mis'
    res_unique = client.get("/v1/departments/mis/unique-courses")
    assert res_unique.status_code == 200
    data_unique = res_unique.json()
    assert len(data_unique) == 1
    assert data_unique[0]["course_code"] == "MIS 101"

    # Uppercase 'MIS'
    res_unique_upper = client.get("/v1/departments/MIS/unique-courses")
    assert res_unique_upper.status_code == 200
    assert len(res_unique_upper.json()) == 1

    # Instructors endpoint with lowercase 'mis'
    res_inst = client.get("/v1/departments/mis/instructors")
    assert res_inst.status_code == 200
    assert len(res_inst.json()) == 1
    assert res_inst.json()[0]["full_name"] == "Birgül Kutlu"


def test_ghost_schedule_term_format_flexibility(isolated_boundary_env):
    client = isolated_boundary_env["client"]

    # Slash term
    res_slash = client.get("/v1/analytics/ghost-schedule/2026/2027-1")
    assert res_slash.status_code == 200
    slash_data = res_slash.json()
    assert len(slash_data) == 1
    assert slash_data[0]["building"] == "New Hall"
    assert slash_data[0]["room_name"] == "NH 101"

    # Hyphen term
    res_dash = client.get("/v1/analytics/ghost-schedule/2026-2027-1")
    assert res_dash.status_code == 200
    assert len(res_dash.json()) == 1

    # Lowercase dept query param
    res_dept = client.get("/v1/analytics/ghost-schedule/2026/2027-1?dept=mis")
    assert res_dept.status_code == 200
    assert len(res_dept.json()) == 1

    # Building filter parameter
    res_bldg = client.get("/v1/analytics/ghost-schedule/2026/2027-1?building=New Hall")
    assert res_bldg.status_code == 200
    assert len(res_bldg.json()) == 1

    res_bldg_none = client.get("/v1/analytics/ghost-schedule/2026/2027-1?building=NonExistent")
    assert res_bldg_none.status_code == 200
    assert len(res_bldg_none.json()) == 0


def test_ghost_schedule_building_fallback_inference(isolated_boundary_env):
    client = isolated_boundary_env["client"]
    db_session = isolated_boundary_env["db"]

    # Room without explicit building column
    room_kb = models.Room(id=20, name="KB 433", building=None, capacity=50)
    course_kb = models.Course(
        id=20,
        term_id="2026/2027-1",
        dept_kisaadi="MIS",
        course_code="MIS 202",
        section="01",
        title="DATA STRUCTURES",
        instructor_id=1,
        credits=3,
        ects=5,
        delivery_method="In-person"
    )
    slot_kb = models.CourseSlot(
        course_id=20,
        day_code="T",
        slot_hour=3,
        slot_title="DATA STRUCTURES",
        room_id=20
    )
    db_session.add_all([room_kb, course_kb, slot_kb])
    db_session.commit()

    res = client.get("/v1/analytics/ghost-schedule/2026/2027-1?dept=MIS")
    assert res.status_code == 200
    items = res.json()
    kb_items = [it for it in items if it["room_name"] == "KB 433"]
    assert len(kb_items) == 1
    # Should infer "Kare Blok" from "KB 433"
    assert kb_items[0]["building"] == "Kare Blok"
    assert kb_items[0]["campus"] == "Kuzey"


def test_ghost_schedule_jf_south_and_ef_north_campus_invariants(isolated_boundary_env):
    client = isolated_boundary_env["client"]
    db_session = isolated_boundary_env["db"]

    # Invariants: JF is in Güney, EF is in Kuzey
    room_jf = models.Room(id=30, name="JF 108", building=None, capacity=40)
    course_jf = models.Course(
        id=30,
        term_id="2026/2027-1",
        dept_kisaadi="PHYS",
        course_code="PHYS 101",
        section="01",
        title="PHYSICS I",
        instructor_id=1,
        credits=4,
        ects=6,
        delivery_method="In-person"
    )
    slot_jf = models.CourseSlot(course_id=30, day_code="W", slot_hour=1, slot_title="PHYSICS", room_id=30)

    room_ef = models.Room(id=31, name="EF 206", building=None, capacity=60)
    course_ef = models.Course(
        id=31,
        term_id="2026/2027-1",
        dept_kisaadi="ED",
        course_code="ED 101",
        section="01",
        title="INTRO TO EDUCATION",
        instructor_id=1,
        credits=3,
        ects=5,
        delivery_method="In-person"
    )
    slot_ef = models.CourseSlot(course_id=31, day_code="W", slot_hour=2, slot_title="EDUCATION", room_id=31)

    db_session.add_all([room_jf, course_jf, slot_jf, room_ef, course_ef, slot_ef])
    db_session.commit()

    res = client.get("/v1/analytics/ghost-schedule/2026/2027-1")
    assert res.status_code == 200
    items = res.json()

    jf_slot = next(it for it in items if it["room_name"] == "JF 108")
    assert jf_slot["building"] == "John Freely Hall"
    assert jf_slot["campus"] == "Güney"

    ef_slot = next(it for it in items if it["room_name"] == "EF 206")
    assert ef_slot["building"] == "Education Faculty"
    assert ef_slot["campus"] == "Kuzey"

    # Test campus filter parameter
    res_guney = client.get("/v1/analytics/ghost-schedule/2026/2027-1?campus=Güney")
    assert res_guney.status_code == 200
    guney_items = res_guney.json()
    assert any(it["room_name"] == "JF 108" for it in guney_items)
    assert not any(it["room_name"] == "EF 206" for it in guney_items)

    res_kuzey = client.get("/v1/analytics/ghost-schedule/2026/2027-1?campus=Kuzey")
    assert res_kuzey.status_code == 200
    kuzey_items = res_kuzey.json()
    assert any(it["room_name"] == "EF 206" for it in kuzey_items)
    assert not any(it["room_name"] == "JF 108" for it in kuzey_items)



def test_scraper_upsert_normalizes_lowercase_department(isolated_boundary_env):
    db_session = isolated_boundary_env["db"]

    course = _upsert_course(
        session=db_session,
        term_id="2026/2027-1",
        dept_kisaadi="mis",
        course_code="MIS 211",
        section="01",
        val_payload={"title": "BUSINESS PROGRAMMING", "credits": 3},
        inst_cache={},
        room_cache={},
        dept_cache={},
        term_cache={}
    )
    db_session.commit()

    assert course is not None
    assert course.dept_kisaadi == "MIS"


def test_scraper_delta_event_normalizes_department(isolated_boundary_env):
    db_session = isolated_boundary_env["db"]
    touched_ids = set()

    delta_item = {
        "change_type": "added",
        "term": "2026/2027-1",
        "department": "mis",
        "course_code": "MIS 450",
        "section": "01",
        "timestamp": "2026-09-01T10:00:00Z",
        "new_value": {
            "title": "ADVANCED MIS",
            "credits": 3
        }
    }

    _apply_delta_event(
        session=db_session,
        item=delta_item,
        inst_cache={},
        room_cache={},
        dept_cache={},
        term_cache={},
        touched_course_ids=touched_ids,
        meili_index=None
    )
    db_session.commit()

    assert len(touched_ids) == 1
    course = db_session.query(models.Course).filter(models.Course.course_code == "MIS 450").first()
    assert course is not None
    assert course.dept_kisaadi == "MIS"


def test_sync_quota_feed_normalizes_department(isolated_boundary_env):
    db_session = isolated_boundary_env["db"]
    mock_client = MagicMock(spec=ScraperClient)
    mock_client.get.return_value = [
        {
            "term": "2026/2027-1",
            "course_code": "MIS 101",
            "section": "01",
            "department": "mis",
            "status": "Open",
            "quota": "50",
            "current": "20",
            "quota_numeric": 50,
            "current_numeric": 20,
            "available": 30,
            "captured_at": "2026-09-01T12:00:00Z"
        }
    ]

    sync_quota_feed(db_session, mock_client, limit=10)
    db_session.commit()

    quota = db_session.query(models.QuotaSnapshot).filter(
        models.QuotaSnapshot.course_code == "MIS 101",
        models.QuotaSnapshot.section == "01"
    ).first()
    assert quota is not None
    assert quota.department == "MIS"


def test_ghost_schedule_hamlin_hall_south_and_lossless_slots(isolated_boundary_env):
    """
    Invariants:
    1. HH (Hamlin Hall) is on Güney Kampüs (not Hisar).
    2. Unassigned rooms (room_id=None) are NOT fabricated via forward-fill across hours or sessions.
    3. Typed session_type and section are emitted on every ghost-schedule item.
    4. 'Campus' is never emitted as a campus name.
    """
    client = isolated_boundary_env["client"]
    db_session = isolated_boundary_env["db"]

    room_hh = models.Room(id=40, name="HH 108 LAB", building=None, capacity=35)
    course_mis = models.Course(
        id=40,
        term_id="2026/2027-1",
        dept_kisaadi="MIS",
        course_code="MIS 131",
        section="01",
        title="INTRO TO ALGORITHMS & PROGRAMMING",
        instructor_id=1,
        credits=4,
        ects=6,
        delivery_method="In-person"
    )
    # Hour 2 has HH 108 LAB, contiguous hour 3 has room_id=None (must stay unassigned, no fabrication)
    slot_hr2 = models.CourseSlot(
        course_id=40,
        day_code="F",
        slot_hour=2,
        slot_title="LAB",
        session_type="lab",
        slot_order=0,
        room_id=40,
    )
    slot_hr3 = models.CourseSlot(
        course_id=40,
        day_code="F",
        slot_hour=3,
        slot_title="LAB",
        session_type="lab",
        slot_order=1,
        room_id=None,
    )

    db_session.add_all([room_hh, course_mis, slot_hr2, slot_hr3])
    db_session.commit()

    res = client.get("/v1/analytics/ghost-schedule/2026/2027-1?dept=MIS")
    assert res.status_code == 200
    items = res.json()

    hh_slots = [it for it in items if it["room_name"] == "HH 108 LAB"]
    assert len(hh_slots) == 1, f"Expected only assigned hour 2 without forward-fill fabrication, got: {hh_slots}"
    assert hh_slots[0]["slot_hour"] == 2
    assert hh_slots[0]["session_type"] == "lab"
    assert hh_slots[0]["section"] == "01"
    assert hh_slots[0]["building"] == "Hamlin Hall"
    assert hh_slots[0]["campus"] == "Güney"
    assert hh_slots[0]["campus"] != "Campus"


def test_normalize_session_type_strict_boundary():
    from app.sync import normalize_session_type

    assert normalize_session_type("class", "P.S.", "MIS 251") == "class"
    assert normalize_session_type("ps", None, None) == "ps"
    assert normalize_session_type("LAB", None, None) == "lab"
    assert normalize_session_type(None, "P.S.", "INFORMATION TECHNOLOGY INFRASTRUCTURES") == "ps"
    assert normalize_session_type(None, "P.S. 1", "CALCULUS I") == "ps"
    assert normalize_session_type(None, "Problem Session", "PHYSICS I") == "ps"
    assert normalize_session_type(None, "Uygulama", "DERS") == "ps"
    assert normalize_session_type(None, "LAB", "PHYSICS I") == "lab"
    assert normalize_session_type(None, "LAB2", "PHYSICS I") == "lab"
    assert normalize_session_type(None, "Laboratuvar", "FİZİK I") == "lab"
    # Primary course titles must NEVER be misclassified as ps/lab
    assert normalize_session_type(None, "GENERAL CHEMISTRY LABORATORY", "GENERAL CHEMISTRY LABORATORY") == "class"
    assert normalize_session_type(None, "GENERAL CHEMISTRY LABORATORY", None) == "class"
    assert normalize_session_type(None, "INTRODUCTION TO PSYCHOLOGY", "INTRODUCTION TO PSYCHOLOGY") == "class"
    assert normalize_session_type(None, "WORKSHOPS IN DESIGN", None) == "class"
    assert normalize_session_type(None, "LABORATORY", "LABORATORY") == "class"


def test_mis251_end_to_end_lossless_rooms_and_ps_distinction(isolated_boundary_env, monkeypatch):
    """MIS 251 (NH 103, HD 301, HD 301 Class + BM B4 P.S. on contiguous T7/T8) survives every backend surface."""
    from app.mcp_server import execute_tool
    from app.sync import _build_meili_document, _sanitize_shifted_payload

    client = isolated_boundary_env["client"]
    db_session = isolated_boundary_env["db"]

    # 1. Ingest MIS 251 via _upsert_course in HTML order (Class T8, Th7, Th8 + P.S. T7)
    mis251_payload = {
        "course_name": "INFORMATION TECHNOLOGY INFRASTRUCTURES",
        "instructor": "BİLGİN METİN",
        "credits": 3,
        "ects": 6,
        "delivery_method": "Face-to-Face",
        "slots": [
            {"day": "T", "hour": 8, "room": "NH 103", "slot_title": "INFORMATION TECHNOLOGY INFRASTRUCTURES", "session_type": "class", "slot_order": 0},
            {"day": "Th", "hour": 7, "room": "HD 301", "slot_title": "INFORMATION TECHNOLOGY INFRASTRUCTURES", "session_type": "class", "slot_order": 1},
            {"day": "Th", "hour": 8, "room": "HD 301", "slot_title": "INFORMATION TECHNOLOGY INFRASTRUCTURES", "session_type": "class", "slot_order": 2},
            {"day": "T", "hour": 7, "room": "BM B4", "slot_title": "P.S.", "session_type": "ps", "slot_order": 3, "instructor": "TA AYŞE"},
        ],
    }
    course = _upsert_course(
        session=db_session,
        term_id="2026/2027-1",
        dept_kisaadi="MIS",
        course_code="MIS 251",
        section="01",
        val_payload=mis251_payload,
        inst_cache={},
        room_cache={},
        dept_cache={},
        term_cache={},
    )
    db_session.commit()
    assert course is not None
    assert [(s.day_code, s.slot_hour, s.room_name, s.session_type, s.slot_order) for s in course.slots] == [
        ("T", 8, "NH 103", "class", 0),
        ("Th", 7, "HD 301", "class", 1),
        ("Th", 8, "HD 301", "class", 2),
        ("T", 7, "BM B4", "ps", 3),
    ]
    assert course.slots[3].instructor is not None
    assert course.slots[3].instructor.full_name == "TA AYŞE"

    # 2. Legacy ROOM_CHANGED delta must match by slot_order (NOT day-sorted!), preserving P.S. vs Class rooms
    legacy_room_delta = {
        "change_type": "room_changed",
        "term": "2026/2027-1",
        "department": "MIS",
        "course_code": "MIS 251",
        "section": "01",
        "timestamp": "2026-09-02T10:00:00Z",
        "new_value": {"rooms": ["NH 103", "HD 301", "HD 301", "BM B4"]},
    }
    _apply_delta_event(db_session, legacy_room_delta, {}, {}, {}, {}, set())
    db_session.commit()
    db_session.refresh(course)
    assert [(s.day_code, s.slot_hour, s.room_name, s.session_type) for s in course.slots] == [
        ("T", 8, "NH 103", "class"),
        ("Th", 7, "HD 301", "class"),
        ("Th", 8, "HD 301", "class"),
        ("T", 7, "BM B4", "ps"),
    ]

    # 3. Structured ROOM_CHANGED delta updates slots losslessly without cross-session room bleed
    structured_room_delta = {
        "change_type": "room_changed",
        "term": "2026/2027-1",
        "department": "MIS",
        "course_code": "MIS 251",
        "section": "01",
        "timestamp": "2026-09-02T11:00:00Z",
        "new_value": {
            "slots": [
                {"day": "T", "hour": 8, "room": "NH 103", "slot_title": "INFORMATION TECHNOLOGY INFRASTRUCTURES", "session_type": "class", "slot_order": 0},
                {"day": "Th", "hour": 7, "room": "HD 301", "slot_title": "INFORMATION TECHNOLOGY INFRASTRUCTURES", "session_type": "class", "slot_order": 1},
                {"day": "Th", "hour": 8, "room": "HD 301", "slot_title": "INFORMATION TECHNOLOGY INFRASTRUCTURES", "session_type": "class", "slot_order": 2},
                {"day": "T", "hour": 7, "room": "BM B4", "slot_title": "P.S.", "session_type": "ps", "slot_order": 3},
            ]
        },
    }
    _apply_delta_event(db_session, structured_room_delta, {}, {}, {}, {}, set())
    db_session.commit()
    db_session.refresh(course)

    # 4. /v1/courses/{id}
    res_detail = client.get(f"/v1/courses/{course.id}")
    assert res_detail.status_code == 200
    detail_slots = res_detail.json()["slots"]
    assert [(s["day_code"], s["slot_hour"], s["room_name"], s["session_type"], s["slot_order"]) for s in detail_slots] == [
        ("T", 8, "NH 103", "class", 0),
        ("Th", 7, "HD 301", "class", 1),
        ("Th", 8, "HD 301", "class", 2),
        ("T", 7, "BM B4", "ps", 3),
    ]

    # 5. /v1/courses/history/MIS%20251 (JSON, JSON-LD, Turtle)
    res_hist = client.get("/v1/courses/history/MIS%20251")
    assert res_hist.status_code == 200
    hist_slots = res_hist.json()[0]["slots"]
    assert [(s["day"], s["hour"], s["room"], s["session_type"], s["slot_order"]) for s in hist_slots] == [
        ("T", 8, "NH 103", "class", 0),
        ("Th", 7, "HD 301", "class", 1),
        ("Th", 8, "HD 301", "class", 2),
        ("T", 7, "BM B4", "ps", 3),
    ]

    res_jsonld = client.get("/v1/courses/history/MIS%20251", headers={"Accept": "application/ld+json"})
    assert res_jsonld.status_code == 200
    course_node = next(n for n in res_jsonld.json()["@graph"] if n["@type"] == "Course")
    sched_nodes = course_node["hasCourseInstance"][0]["courseSchedule"]
    assert any(n["name"] == "P.S." and n["byDay"] == "https://schema.org/Tuesday" and n["location"]["name"] == "BM B4" for n in sched_nodes)
    assert any(n["name"] == "Class" and n["byDay"] == "https://schema.org/Thursday" and n["location"]["name"] == "HD 301" for n in sched_nodes)

    res_ttl = client.get("/v1/courses/history/MIS%20251", headers={"Accept": "text/turtle"})
    assert res_ttl.status_code == 200
    assert 'schema:name "P.S."' in res_ttl.text
    assert 'schema:name "Class"' in res_ttl.text

    # 6. /v1/search (PG fallback) & Meilisearch document parity
    failing_meili = MagicMock()
    failing_meili.index.side_effect = RuntimeError("force pg fallback")
    monkeypatch.setattr("app.main.MEILI_CLIENT", failing_meili)
    res_search = client.get("/v1/search?q=MIS%20251")
    assert res_search.status_code == 200
    pg_hit = res_search.json()["hits"][0]
    meili_doc = _build_meili_document(course, {})
    assert pg_hit["slots"] == meili_doc["slots"]
    assert [(s["day_code"], s["slot_hour"], s["room_name"], s["session_type"]) for s in pg_hit["slots"]] == [
        ("T", 8, "NH 103", "class"),
        ("Th", 7, "HD 301", "class"),
        ("Th", 8, "HD 301", "class"),
        ("T", 7, "BM B4", "ps"),
    ]

    # 7. /v1/analytics/ghost-schedule/{term}
    res_ghost = client.get("/v1/analytics/ghost-schedule/2026/2027-1?dept=MIS")
    assert res_ghost.status_code == 200
    mis251_ghost = [g for g in res_ghost.json() if g["course_code"] == "MIS 251"]
    assert {(g["day_code"], g["slot_hour"], g["room_name"], g["session_type"], g["section"]) for g in mis251_ghost} == {
        ("T", 8, "NH 103", "class", "01"),
        ("Th", 7, "HD 301", "class", "01"),
        ("Th", 8, "HD 301", "class", "01"),
        ("T", 7, "BM B4", "ps", "01"),
    }

    # 8. POST /v1/optimizer/schedule
    res_opt = client.post(
        "/v1/optimizer/schedule",
        json={"term_id": "2026/2027-1", "target_courses": ["MIS 251"]},
    )
    assert res_opt.status_code == 200
    sec = res_opt.json()["combinations"][0]["sections"][0]
    assert sec["id"] == course.id
    assert [(s["day_code"], s["slot_hour"], s["room_name"], s["session_type"], s["slot_order"]) for s in sec["slots"]] == [
        ("T", 8, "NH 103", "class", 0),
        ("Th", 7, "HD 301", "class", 1),
        ("Th", 8, "HD 301", "class", 2),
        ("T", 7, "BM B4", "ps", 3),
    ]

    # 9. GET /v1/courses/MIS%20251/schedule.ics
    res_ics = client.get("/v1/courses/MIS%20251/schedule.ics")
    assert res_ics.status_code == 200
    ics = res_ics.text
    assert "SUMMARY:MIS 251.01 [P.S.] - INFORMATION TECHNOLOGY INFRASTRUCTURES" in ics
    assert "SUMMARY:MIS 251.01 - INFORMATION TECHNOLOGY INFRASTRUCTURES" in ics
    assert "Session: P.S." in ics
    assert "LOCATION:BM B4" in ics
    assert "LOCATION:NH 103" in ics
    assert "LOCATION:HD 301" in ics
    assert "2026-2027-1-ps-T-7" in ics

    # 10. MCP Server tools
    mcp_search = execute_tool("boun_search_courses", {"query": "MIS 251"}, db_session)
    mcp_hist = execute_tool("boun_get_course_history", {"course_code": "MIS 251"}, db_session)
    assert [(s["day"], s["hour"], s["room"], s["session_type"]) for s in mcp_search["courses"][0]["slots"]] == [
        ("T", 8, "NH 103", "class"),
        ("Th", 7, "HD 301", "class"),
        ("Th", 8, "HD 301", "class"),
        ("T", 7, "BM B4", "ps"),
    ]
    assert mcp_hist["history"][0]["slots"] == mcp_search["courses"][0]["slots"]

    # 11. Shifted payload sanitizer must NOT replicate rooms[0] across mismatched hours
    shifted = _sanitize_shifted_payload(
        {
            "course_name": "MIS 251",
            "instructor": "Info",
            "delivery_method": "345",
            "exam_date": "NH 103",
            "slots": [
                {"day": "B", "hour": "", "room": "", "slot_title": "P.S."},
                {"day": "M", "hour": "", "room": ""},
            ],
        }
    )
    assert [s["room"] for s in shifted["slots"]] == ["NH 103", "", ""]
    assert shifted["slots"][0]["slot_title"] == "P.S."
    assert shifted["slots"][0]["session_type"] == "ps"


def test_migrate_to_pg_dedups_and_populates_typed_slots(tmp_path):
    import sqlite3

    from scripts.migrate_to_pg import _migrate_courses_and_slots, _migrate_instructors_and_rooms, _migrate_terms

    sqlite_path = tmp_path / "mini_schedules.db"
    sconn = sqlite3.connect(sqlite_path)
    sconn.executescript(
        """
        CREATE TABLE courses (
            id INTEGER PRIMARY KEY, term TEXT, department TEXT, course_code TEXT, section TEXT,
            course_name TEXT, instructor TEXT, credits TEXT, ects TEXT, delivery_method TEXT
        );
        CREATE TABLE course_slots (
            id INTEGER PRIMARY KEY, course_id INTEGER, day TEXT, hour TEXT, room TEXT, slot_title TEXT, instructor TEXT
        );
        INSERT INTO courses VALUES
            (1, '2025/2026-1', 'MIS', 'MIS 251', '01', 'INFORMATION TECHNOLOGY INFRASTRUCTURES', 'BİLGİN METİN', '3', '6', ''),
            (2, '2025/2026-1', 'MIS', 'MIS 251', '01', 'DUPLICATE ROW', 'BİLGİN METİN', '3', '6', ''),
            (3, '2025/2026-1', 'MIS', '', '01', 'EMPTY CODE', 'STAFF', '0', '0', '');
        INSERT INTO course_slots VALUES
            (10, 1, 'T', '8', 'NH 103', 'INFORMATION TECHNOLOGY INFRASTRUCTURES', 'BİLGİN METİN'),
            (11, 1, 'Th', '7', 'HD 301', 'INFORMATION TECHNOLOGY INFRASTRUCTURES', 'BİLGİN METİN'),
            (12, 1, 'Th', '8', 'HD 301', 'INFORMATION TECHNOLOGY INFRASTRUCTURES', 'BİLGİN METİN'),
            (13, 1, 'T', '7', 'BM B4', 'P.S.', 'TA AYŞE'),
            (14, 2, 'M', '1', 'NH 101', 'DUPLICATE ROW', 'BİLGİN METİN');
        """
    )
    sconn.commit()

    pg_engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(pg_engine)
    session = sessionmaker(bind=pg_engine)()
    try:
        session.add(models.Department(kisaadi="MIS", bolum="MANAGEMENT INFORMATION SYSTEMS"))
        session.commit()
        _migrate_terms(session, sconn)
        _migrate_instructors_and_rooms(session, sconn)
        _migrate_courses_and_slots(session, sconn)

        courses = session.query(models.Course).all()
        assert len(courses) == 1
        assert courses[0].course_code == "MIS 251"
        assert [(s.day_code, s.slot_hour, s.room_name, s.session_type, s.slot_order) for s in courses[0].slots] == [
            ("T", 8, "NH 103", "class", 0),
            ("Th", 7, "HD 301", "class", 1),
            ("Th", 8, "HD 301", "class", 2),
            ("T", 7, "BM B4", "ps", 3),
        ]
        assert courses[0].slots[3].instructor is not None
        assert courses[0].slots[3].instructor.full_name == "TA AYŞE"
    finally:
        session.close()
        sconn.close()


def test_alembic_0005_typed_course_slots_upgrade_backfill_and_downgrade(tmp_path, monkeypatch):
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect as sa_inspect
    from sqlalchemy import text

    db_file = tmp_path / "alembic_0005.db"
    db_url = f"sqlite:///{db_file}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    alembic_ini = Path(__file__).resolve().parent.parent / "alembic.ini"
    cfg = Config(str(alembic_ini))

    command.upgrade(cfg, "0004")

    eng = create_engine(db_url)
    try:
        with eng.begin() as conn:
            conn.execute(text("INSERT INTO terms (id, academic_year, semester_num) VALUES ('2025/2026-1', '2025/2026', 1)"))
            conn.execute(text("INSERT INTO departments (kisaadi, bolum) VALUES ('MIS', 'MIS')"))
            conn.execute(
                text(
                    "INSERT INTO courses (id, term_id, dept_kisaadi, course_code, section, title, has_syllabus) "
                    "VALUES (1, '2025/2026-1', 'MIS', 'MIS 251', '01', 'INFORMATION TECHNOLOGY INFRASTRUCTURES', 0), "
                    "(2, '2025/2026-1', 'MIS', 'CHEM 101', '01', 'GENERAL CHEMISTRY LABORATORY', 0)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO course_slots (id, course_id, day_code, slot_hour, slot_title) VALUES "
                    "(10, 1, 'T', 8, 'INFORMATION TECHNOLOGY INFRASTRUCTURES'), "
                    "(11, 1, 'T', 7, 'P.S.'), "
                    "(12, 1, 'Th', 7, 'LAB'), "
                    "(13, 2, 'M', 3, 'GENERAL CHEMISTRY LABORATORY')"
                )
            )

        command.upgrade(cfg, "0005")
        with eng.connect() as conn:
            rows = conn.execute(
                text("SELECT id, session_type, slot_order FROM course_slots ORDER BY id")
            ).fetchall()
        assert rows == [(10, "class", 0), (11, "ps", 1), (12, "lab", 2), (13, "class", 0)]
        cols = {c["name"] for c in sa_inspect(eng).get_columns("course_slots")}
        assert {"session_type", "slot_order", "instructor_id"}.issubset(cols)

        command.downgrade(cfg, "0004")
        cols_after = {c["name"] for c in sa_inspect(eng).get_columns("course_slots")}
        assert "session_type" not in cols_after
        assert "slot_order" not in cols_after
        assert "instructor_id" not in cols_after
    finally:
        eng.dispose()


def test_clean_float_preserves_decimals_and_rejects_invalid():
    from scripts.migrate_to_pg import clean_float

    assert clean_float("7.50") == 7.5
    assert clean_float("3.50") == 3.5
    assert clean_float("3") == 3.0
    assert clean_float("7,5") == 7.5
    assert clean_float(6) == 6.0
    assert clean_float("") is None
    assert clean_float("   ") is None
    assert clean_float(None) is None
    assert clean_float(float("nan")) is None
    assert clean_float(float("inf")) is None
    assert clean_float(True) is None
    assert clean_float("N/A") is None


def test_alembic_0006_dedup_numeric_and_4tuple_key(tmp_path, monkeypatch):
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect as sa_inspect
    from sqlalchemy import text

    db_file = tmp_path / "alembic_0006.db"
    db_url = f"sqlite:///{db_file}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    alembic_ini = Path(__file__).resolve().parent.parent / "alembic.ini"
    cfg = Config(str(alembic_ini))
    command.upgrade(cfg, "0005")

    eng = create_engine(db_url)
    try:
        with eng.begin() as conn:
            conn.execute(text("INSERT INTO terms (id, academic_year, semester_num) VALUES ('2025/2026-1', '2025/2026', 1)"))
            conn.execute(text("INSERT INTO departments (kisaadi, bolum) VALUES ('CMPE', 'CMPE'), ('MATH', 'MATH')"))
            conn.execute(
                text(
                    "INSERT INTO courses (id, term_id, dept_kisaadi, course_code, section, title, credits, ects, has_syllabus) VALUES "
                    "(1, '2025/2026-1', NULL, 'HIST 101', NULL, 'HIST', 3, 5, 0), "
                    "(2, '2025/2026-1', NULL, 'HIST 101', NULL, 'HIST DUP', 3, 5, 0), "
                    "(3, '2025/2026-1', 'CMPE', 'CROSS 200', '01', 'CROSS CMPE', 3, 6, 0)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO course_slots (id, course_id, day_code, slot_hour, slot_title, session_type, slot_order) VALUES "
                    "(10, 2, 'M', 1, 'HIST', 'class', 0)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO quota_snapshots (id, term_id, course_code, section, department, captured_at) VALUES "
                    "(1, '2025/2026-1', 'HIST 101', NULL, NULL, '2026-01-01T00:00:00Z'), "
                    "(2, '2025/2026-1', 'HIST 101', NULL, NULL, '2026-01-01T00:00:00Z')"
                )
            )

        command.upgrade(cfg, "0006")
        insp = sa_inspect(eng)
        uqs = {uq["name"]: uq["column_names"] for uq in insp.get_unique_constraints("courses")}
        assert "uq_courses_term_code_section" not in uqs
        assert uqs["uq_courses_term_dept_code_section"] == ["term_id", "dept_kisaadi", "course_code", "section"]

        with eng.begin() as conn:
            # Cross-listed course with same (term, code, section) but different dept_kisaadi is now allowed
            conn.execute(
                text(
                    "INSERT INTO courses (id, term_id, dept_kisaadi, course_code, section, title, credits, ects, has_syllabus) "
                    "VALUES (4, '2025/2026-1', 'MATH', 'CROSS 200', '01', 'CROSS MATH', 3.5, 7.5, 0)"
                )
            )
            long_cursor = '{"upsert": [' + ",".join(str(i) for i in range(40)) + "]}"
            conn.execute(
                text("INSERT INTO sync_state (feed_name, last_cursor) VALUES ('meili_pending', :cur)"),
                {"cur": long_cursor},
            )

        with eng.connect() as conn:
            courses = conn.execute(text("SELECT id, course_code, credits, ects FROM courses ORDER BY id")).fetchall()
            slots = conn.execute(text("SELECT id, course_id FROM course_slots")).fetchall()
            quotas = conn.execute(text("SELECT id FROM quota_snapshots")).fetchall()
        assert courses == [(1, "HIST 101", 3, 5), (3, "CROSS 200", 3, 6), (4, "CROSS 200", 3.5, 7.5)]
        assert slots == [(10, 1)]
        assert quotas == [(1,)]

        command.downgrade(cfg, "0005")
        uqs_after = {uq["name"] for uq in sa_inspect(eng).get_unique_constraints("courses")}
        assert "uq_courses_term_code_section" in uqs_after
        assert "uq_courses_term_dept_code_section" not in uqs_after
    finally:
        eng.dispose()


def test_migrate_to_pg_partial_live_rows_idempotency_and_ects_float(tmp_path, monkeypatch):
    import sqlite3

    import scripts.migrate_to_pg as mig

    target_db = tmp_path / "target_pg_sim.db"
    target_url = f"sqlite:///{target_db}"
    monkeypatch.setenv("DATABASE_URL", target_url)

    # Pre-seed target DB with 1 partial live course at id=1 (colliding PK with SQLite!)
    target_engine = create_engine(target_url)
    Base.metadata.create_all(target_engine)
    with sessionmaker(bind=target_engine)() as db:
        db.add(models.Term(id="2026/2027-1", academic_year="2026/2027", semester_num=1))
        db.add(models.Department(kisaadi="MIS", bolum="MANAGEMENT INFORMATION SYSTEMS"))
        db.add(models.Instructor(id=1, full_name="BİLGİN METİN"))
        db.add(models.Room(id=1, name="NH 103"))
        db.add(
            models.Course(
                id=1,
                term_id="2026/2027-1",
                dept_kisaadi="MIS",
                course_code="MIS 251",
                section="01",
                title="LIVE COURSE",
                instructor_id=1,
                credits=3,
                ects=6,
            )
        )
        db.add(models.CourseSlot(id=1, course_id=1, day_code="M", slot_hour=1, slot_title="LIVE SLOT", room_id=1))
        db.commit()

    # Partial DB without historical_seed_v1 must NOT be treated as already migrated
    assert mig._already_migrated(target_engine) is False
    target_engine.dispose()

    # Build mini schedules.db where SQLite id=1 is a DIFFERENT course and id=2 duplicates live MIS 251
    sqlite_path = tmp_path / "schedules.db"
    sconn = sqlite3.connect(sqlite_path)
    sconn.executescript(
        """
        CREATE TABLE courses (
            id INTEGER PRIMARY KEY, term TEXT, department TEXT, course_code TEXT, section TEXT,
            course_name TEXT, instructor TEXT, credits TEXT, ects TEXT, delivery_method TEXT
        );
        CREATE TABLE course_slots (
            id INTEGER PRIMARY KEY, course_id INTEGER, day TEXT, hour TEXT, room TEXT, slot_title TEXT, instructor TEXT
        );
        INSERT INTO courses VALUES
            (1, '2025/2026-1', 'CMPE', 'CMPE 150', '01', 'INTRO COMP', 'BİLGİN METİN', '3.5', '7.50', ''),
            (2, '2026/2027-1', 'MIS', 'MIS 251', '01', 'HISTORICAL DUP OF LIVE', 'BİLGİN METİN', '3', '6', ''),
            (3, '2025/2026-1', 'MATH', 'CMPE 150', '01', 'CROSS LISTED', 'ADA LOVELACE', '3', '6', ''),
            (4, '2024/2025-2', 'CE', 'ENGG110', '01', 'ENGG ONE', 'STAFF', '3', '5', ''),
            (5, '2024/2025-2', 'CE', 'ENGG110', '01', 'ENGG DUP', 'STAFF', '3', '5', '');
        INSERT INTO course_slots VALUES
            (10, 1, 'T', '3', 'NH 103', 'INTRO COMP', 'BİLGİN METİN'),
            (11, 1, 'T', '4', 'BM B4', 'P.S.', 'TA AYŞE'),
            (12, 2, 'Th', '7', 'NH 103', 'SHOULD NOT BE ADDED TO LIVE', 'BİLGİN METİN'),
            (13, 3, 'W', '2', 'NH 103', 'CROSS LISTED', 'ADA LOVELACE');
        """
    )
    sconn.commit()
    sconn.close()

    dept_csv = tmp_path / "departments.csv"
    dept_csv.write_text("kisaadi,bolum\nMIS,MIS\nCMPE,CMPE\nMATH,MATH\nCE,CE\n", encoding="utf-8")

    monkeypatch.setattr(mig, "find_data_file", lambda name: str(sqlite_path if name == "schedules.db" else dept_csv))
    mig.migrate()

    verify_engine = create_engine(target_url)
    try:
        assert mig._already_migrated(verify_engine) is True
        with sessionmaker(bind=verify_engine)() as db:
            live = db.query(models.Course).filter_by(id=1).one()
            assert live.course_code == "MIS 251"
            assert [s.slot_title for s in live.slots] == ["LIVE SLOT"]

            cmpe = db.query(models.Course).filter_by(dept_kisaadi="CMPE", course_code="CMPE 150").one()
            assert cmpe.id != 1
            assert cmpe.credits == 3.5
            assert cmpe.ects == 7.5
            assert [(s.day_code, s.slot_hour, s.session_type) for s in cmpe.slots] == [
                ("T", 3, "class"),
                ("T", 4, "ps"),
            ]

            math_cross = db.query(models.Course).filter_by(dept_kisaadi="MATH", course_code="CMPE 150").one()
            assert math_cross.ects == 6.0
            assert len(math_cross.slots) == 1

            engg_rows = db.query(models.Course).filter_by(course_code="ENGG110").all()
            assert len(engg_rows) == 1

            seed_state = db.get(models.SyncState, "historical_seed_v1")
            assert seed_state is not None
            assert seed_state.last_cursor == "completed"
    finally:
        verify_engine.dispose()


def test_init_all_acquires_lock_first_and_skips_meili_when_unavailable(monkeypatch):
    import scripts.init_all as init_all

    call_order: list[str] = []
    fake_conn = MagicMock()
    fake_engine = MagicMock()

    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost/db")
    monkeypatch.setattr(init_all, "wait_for_postgres", lambda: call_order.append("wait_for_postgres"))

    def fake_acquire(db_url):
        call_order.append("acquire_lock")
        return fake_engine, fake_conn

    monkeypatch.setattr(init_all, "_acquire_init_lock", fake_acquire)
    monkeypatch.setattr(init_all, "_release_init_lock", lambda e, c: call_order.append("release_lock"))
    monkeypatch.setattr(init_all, "wait_for_meilisearch", lambda: (call_order.append("wait_for_meilisearch"), False)[1])
    monkeypatch.setattr(init_all, "wait_for_redis", lambda: call_order.append("wait_for_redis"))
    monkeypatch.setattr(init_all, "run_alembic_migrations", lambda: call_order.append("run_alembic_migrations"))
    monkeypatch.setattr(init_all, "migrate", lambda: call_order.append("migrate"))
    monkeypatch.setattr(init_all, "sync_meilisearch", lambda: call_order.append("sync_meilisearch"))
    monkeypatch.setattr(init_all, "invalidate_redis_cache", lambda: call_order.append("invalidate_redis_cache"))

    init_all.main()
    assert call_order == [
        "wait_for_postgres",
        "acquire_lock",
        "wait_for_meilisearch",
        "wait_for_redis",
        "run_alembic_migrations",
        "migrate",
        "invalidate_redis_cache",
        "release_lock",
    ]


def test_wait_for_services_fail_fast_db_and_nonfatal_meili(monkeypatch):
    import wait_for_services

    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        wait_for_services.wait_for_postgres(timeout=0)

    monkeypatch.delenv("MEILI_MASTER_KEY", raising=False)
    assert wait_for_services.wait_for_meilisearch(timeout=0, required=False) is False
    with pytest.raises(RuntimeError, match="MEILI_MASTER_KEY"):
        wait_for_services.wait_for_meilisearch(timeout=0, required=True)


def test_turkish_search_folding_tba_parity_and_meili_resilience(monkeypatch):
    import app.main as main_mod
    from app.mcp_server import _tool_search_courses
    from app.sync import fold_turkish_ascii
    from fastapi_cache import FastAPICache
    from fastapi_cache.backends.inmemory import InMemoryBackend
    from sqlalchemy.exc import OperationalError

    # Folding parity: Turkish specials, NFKD compatibility, combining marks, ZWSP, German ß
    assert fold_turkish_ascii("NAZIM ZİYA PERDAHÇI") == "nazim ziya perdahci"
    assert fold_turkish_ascii("Nazım Ziya Perdahçı") == "nazim ziya perdahci"
    assert fold_turkish_ascii("\u0301 CMPE\u200b150 Lab² Weiß x\u1ab0y") == "cmpe150 lab2 weiss xy"

    # Meilisearch filter whitespace & TBA canonicalization
    assert main_mod._build_meili_filter(None, None, "   ", None) is None
    assert main_mod._build_meili_filter(None, None, "  TBA  ", None) == "instructor = 'TBA'"
    assert main_mod._build_meili_filter(None, None, "tba", None) == "instructor = 'TBA'"

    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng)()
    try:
        db.add_all([
            models.Term(id="2025-2026-1", academic_year="2025-2026", semester_num=1),
            models.Department(kisaadi="MIS", bolum="Management Information Systems"),
            models.Department(kisaadi="CMPE", bolum="Computer Engineering"),
            models.Instructor(id=1, full_name="NAZIM ZİYA PERDAHÇI"),
            models.Instructor(id=2, full_name="Artun Sofuoğlu"),
            models.Instructor(id=3, full_name="MELISSA HOŞBOYAR"),
            models.Instructor(id=4, full_name="MELİSSA HOSBOYAR"),
            models.Course(
                id=1, term_id="2025-2026-1", dept_kisaadi="MIS", course_code="MIS 101",
                section="01", title="Intro MIS", instructor_id=1, credits=3, ects=6,
            ),
            models.Course(
                id=2, term_id="2025-2026-1", dept_kisaadi="CMPE", course_code="CMPE 300",
                section="01", title="TBA Lab", instructor_id=None, credits=3, ects=6,
            ),
            models.Course(
                id=3, term_id="2025-2026-1", dept_kisaadi="CMPE", course_code="CMPE 150",
                section="01", title="Mechanics", instructor_id=2, credits=3, ects=6,
            ),
        ])
        db.commit()

        # PG fallback TBA + ASCII instructor + folded q search + word-prefix no false positive
        assert main_mod._search_courses_from_db(db, "", None, None, "TBA", None, "asc", 20, 0)["totalHits"] == 1
        assert main_mod._search_courses_from_db(db, "", None, None, "Nazim Ziya Perdahci", None, "asc", 20, 0)["totalHits"] == 1
        assert main_mod._search_courses_from_db(db, "perdahci", None, None, None, None, "asc", 20, 0)["totalHits"] == 1

        # MCP search: Turkish folded instructor, department name, TBA filter, word-prefix guard, instructor_id present
        mcp_perdahci = _tool_search_courses({"query": "perdahci"}, db)
        assert mcp_perdahci["count"] == 1 and mcp_perdahci["courses"][0]["instructor_id"] == 1
        assert _tool_search_courses({"query": "art of"}, db)["count"] == 0
        assert _tool_search_courses({"query": "Computer Engineering"}, db)["count"] == 2
        assert _tool_search_courses({"query": "", "instructor": "TBA"}, db)["count"] == 1

        # FastAPI endpoints: /v1/instructors, no-store cache non-poisoning, and PG-down resilience
        FastAPICache.init(
            InMemoryBackend(),
            prefix="search-hygiene-test",
            coder=main_mod.ResponseAwareJsonCoder,
            key_builder=main_mod.custom_key_builder,
        )
        app.dependency_overrides[get_db] = lambda: db
        client = TestClient(app, raise_server_exceptions=False)

        inst_res = client.get("/v1/instructors", params={"q": "perdahci"})
        assert inst_res.status_code == 200
        assert [row["id"] for row in inst_res.json()] == [1]

        # Empty Meilisearch startup fallback must NOT poison Redis cache after recovery
        class FlakyIndex:
            empty = True
            calls = 0

            def search(self, q, opts):
                self.calls += 1
                if self.empty:
                    return {"hits": [], "totalHits": 0, "estimatedTotalHits": 0}
                return {"hits": [{"id": 1, "course_code": "MIS 101"}], "totalHits": 1, "estimatedTotalHits": 1}

            def get_stats(self):
                return {"numberOfDocuments": 0 if self.empty else 1}

        flaky = FlakyIndex()
        monkeypatch.setattr(main_mod, "MEILI_CLIENT", MagicMock(index=MagicMock(return_value=flaky)))
        r1 = client.get("/v1/search?q=MIS")
        assert r1.status_code == 200 and r1.headers.get("cache-control") == "no-store"
        flaky.empty = False
        r2 = client.get("/v1/search?q=MIS")
        assert r2.status_code == 200 and flaky.calls == 2

        # PG OperationalError during instructor lookup must degrade gracefully (HTTP 200), never 500
        broken_db = MagicMock()
        broken_db.query.side_effect = OperationalError("SELECT", {}, Exception("PG down"))
        app.dependency_overrides[get_db] = lambda: broken_db
        r_pg_down = client.get("/v1/search?instructor=Albert%20Long")
        assert r_pg_down.status_code == 200
    finally:
        app.dependency_overrides.clear()
        db.close()
        eng.dispose()

