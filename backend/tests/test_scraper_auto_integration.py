import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from app import models
from app.database import Base, get_db
from app.main import app
from app.sync import (
    apply_deltas_batch,
    ensure_schema_columns,
    upsert_course_catalog,
    verify_webhook_signature,
)
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


@pytest.fixture
def test_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = TestingSession()

    def override_get_db():
        try:
            yield session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    yield session
    session.close()
    app.dependency_overrides.clear()


@pytest.fixture
def client(test_db):
    return TestClient(app)


def _sign_webhook(secret: str, timestamp: str, event_type: str, raw_bytes: bytes) -> str:
    signed = f"{timestamp}.{event_type}.".encode() + raw_bytes
    return f"sha256={hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()}"


def test_verify_webhook_signature(monkeypatch):
    secret = "my_secret_key"
    payload = b'{"event":"test"}'
    valid_sig = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()

    assert verify_webhook_signature(payload, valid_sig, secret) is True
    assert verify_webhook_signature(payload, f"sha256={valid_sig}", secret) is True
    assert verify_webhook_signature(payload, "invalid_signature", secret) is False
    assert verify_webhook_signature(payload, None, secret) is False
    # Fail-closed by default when secret is unset
    assert verify_webhook_signature(payload, None, None) is False

    # Replay-window + timestamp/event-bound signature
    now_ts = datetime.now(UTC).isoformat()
    bound_sig = _sign_webhook(secret, now_ts, "courses.deltas", payload)
    assert verify_webhook_signature(payload, bound_sig, secret, timestamp=now_ts, event_type="courses.deltas") is True
    assert verify_webhook_signature(payload, bound_sig, secret, timestamp=now_ts, event_type="scrape.summary") is False
    stale_ts = (datetime.now(UTC) - timedelta(seconds=600)).isoformat()
    stale_sig = _sign_webhook(secret, stale_ts, "courses.deltas", payload)
    assert verify_webhook_signature(payload, stale_sig, secret, timestamp=stale_ts, event_type="courses.deltas") is False

    # Explicit local opt-in only in dev/test environments
    monkeypatch.setenv("ALLOW_INSECURE_WEBHOOK", "1")
    monkeypatch.setenv("ENVIRONMENT", "development")
    assert verify_webhook_signature(payload, None, None) is True
    monkeypatch.setenv("ENVIRONMENT", "production")
    assert verify_webhook_signature(payload, None, None) is False


def test_webhook_unauthorized_when_secret_set(client, monkeypatch):
    monkeypatch.setenv("WEBHOOK_SECRET", "supersecret123")
    payload = json.dumps({"event": "courses.deltas", "deltas": []})

    response = client.post(
        "/v1/webhooks/scraper",
        content=payload,
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid webhook signature"

    # Missing X-Boun-Timestamp rejected even if legacy body signature is supplied
    raw_bytes = payload.encode("utf-8")
    legacy_sig = hmac.new(b"supersecret123", raw_bytes, hashlib.sha256).hexdigest()
    res_no_ts = client.post(
        "/v1/webhooks/scraper",
        content=raw_bytes,
        headers={"Content-Type": "application/json", "X-Boun-Signature": legacy_sig},
    )
    assert res_no_ts.status_code == 401

    # Expired timestamp rejected
    expired_ts = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
    expired_sig = _sign_webhook("supersecret123", expired_ts, "courses.deltas", raw_bytes)
    res_expired = client.post(
        "/v1/webhooks/scraper",
        content=raw_bytes,
        headers={
            "Content-Type": "application/json",
            "X-Boun-Signature": expired_sig,
            "X-Boun-Timestamp": expired_ts,
            "X-Boun-Event": "courses.deltas",
        },
    )
    assert res_expired.status_code == 401


def test_webhook_deltas_ingestion(client, test_db, monkeypatch):
    secret = "secret_for_test"
    monkeypatch.setenv("WEBHOOK_SECRET", secret)
    monkeypatch.setattr("app.main.MEILI_CLIENT", MagicMock())

    delta_payload = {
        "event": "courses.deltas",
        "term": "2026/2027-1",
        "count": 1,
        "timestamp": "2026-09-23T18:00:00Z",
        "deltas": [
            {
                "change_type": "added",
                "term": "2026/2027-1",
                "department": "CMPE",
                "course_code": "CMPE 150",
                "section": "01",
                "timestamp": "2026-09-23T18:00:00Z",
                "new_value": {
                    "course_name": "INTRODUCTION TO COMPUTING",
                    "instructor": "SUZAN USKUDARLI",
                    "credits": 3.5,
                    "ects": 7.5,
                    "slots": [
                        {"day": "M", "hour": 3, "room": "BMB 1"},
                        {"day": "M", "hour": 4, "room": ""},
                        {"day": "Th", "hour": 2, "room": "BMB 1"}
                    ]
                }
            }
        ]
    }

    raw_bytes = json.dumps(delta_payload).encode("utf-8")
    ts = datetime.now(UTC).isoformat()
    sig = _sign_webhook(secret, ts, "courses.deltas", raw_bytes)

    response = client.post(
        "/v1/webhooks/scraper",
        content=raw_bytes,
        headers={
            "Content-Type": "application/json",
            "X-Boun-Signature": sig,
            "X-Boun-Timestamp": ts,
            "X-Boun-Event": "courses.deltas",
        },
    )
    assert response.status_code == 200
    res_data = response.json()
    assert res_data["status"] == "ok"
    assert res_data["event"] == "courses.deltas"
    assert res_data["received_count"] == 1
    assert res_data["touched_courses"] == 1

    # Verify course exists in PostgreSQL with float credits/ects
    course = test_db.query(models.Course).filter(models.Course.course_code == "CMPE 150").first()
    assert course is not None
    assert course.title == "INTRODUCTION TO COMPUTING"
    assert course.instructor.full_name == "SUZAN USKUDARLI"
    assert course.credits == pytest.approx(3.5)
    assert course.ects == pytest.approx(7.5)

    # Verify lossless slot persistence (unassigned room stays None, no forward-fill fabrication)
    slots = sorted(course.slots, key=lambda s: (s.slot_order, s.id))
    assert len(slots) == 3
    # Hour 3 on Monday
    assert slots[0].day_code == "M" and slots[0].slot_hour == 3
    assert slots[0].room.name == "BMB 1"
    assert slots[0].session_type == "class"
    assert slots[0].slot_order == 0
    # Hour 4 on Monday (was blank in payload, remains unassigned rather than fabricated)
    assert slots[1].day_code == "M" and slots[1].slot_hour == 4
    assert slots[1].room is None
    assert slots[1].slot_order == 1
    # Hour 2 on Thursday
    assert slots[2].day_code == "Th" and slots[2].slot_hour == 2
    assert slots[2].room.name == "BMB 1"
    assert slots[2].slot_order == 2


def test_webhook_scrape_summary(client, test_db, monkeypatch):
    secret = "summary_secret_key"
    monkeypatch.setenv("WEBHOOK_SECRET", secret)

    summary_payload = {
        "event": "scrape.summary",
        "run_id": "run-test-99",
        "term": "2026/2027-1",
        "status": "completed",
        "total_courses": 1500,
        "total_slots": 3200,
        "changes_detected": 12,
        "started_at": "2026-09-23T18:00:00Z",
        "completed_at": "2026-09-23T18:05:00Z"
    }

    raw_bytes = json.dumps(summary_payload).encode("utf-8")
    ts = datetime.now(UTC).isoformat()
    sig = _sign_webhook(secret, ts, "scrape.summary", raw_bytes)

    response = client.post(
        "/v1/webhooks/scraper",
        content=raw_bytes,
        headers={
            "Content-Type": "application/json",
            "X-Boun-Signature": sig,
            "X-Boun-Timestamp": ts,
            "X-Boun-Event": "scrape.summary",
        },
    )
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["run_id"] == "run-test-99"

    # Verify SyncState was updated on canonical upstream_run and upstream_run_meta keys
    state = test_db.query(models.SyncState).filter(models.SyncState.feed_name == "upstream_run").first()
    assert state is not None
    assert state.last_cursor == "2026-09-23T18:05:00Z"
    meta_state = test_db.query(models.SyncState).filter(models.SyncState.feed_name == "upstream_run_meta").first()
    assert meta_state is not None
    meta = json.loads(meta_state.last_cursor)
    assert meta["run_id"] == "run-test-99"
    assert meta["status"] == "completed"


def test_webhook_meili_failure_persists_meili_pending_and_returns_200(client, test_db, monkeypatch):
    secret = "meili_fail_secret"
    monkeypatch.setenv("WEBHOOK_SECRET", secret)
    failing_meili_index = MagicMock()
    failing_meili_index.add_documents.side_effect = RuntimeError("Meili down")
    failing_meili_client = MagicMock()
    failing_meili_client.index.return_value = failing_meili_index
    monkeypatch.setattr("app.main.MEILI_CLIENT", failing_meili_client)

    payload = {
        "event": "courses.deltas",
        "deltas": [
            {
                "change_type": "added",
                "term": "2026/2027-1",
                "department": "CMPE",
                "course_code": "CMPE 220",
                "section": "01",
                "timestamp": "2026-09-23T18:00:00Z",
                "new_value": {"course_name": "DISCRETE", "credits": 3, "ects": 6, "slots": []},
            }
        ],
    }
    raw_bytes = json.dumps(payload).encode("utf-8")
    ts = datetime.now(UTC).isoformat()
    sig = _sign_webhook(secret, ts, "courses.deltas", raw_bytes)

    res = client.post(
        "/v1/webhooks/scraper",
        content=raw_bytes,
        headers={
            "Content-Type": "application/json",
            "X-Boun-Signature": sig,
            "X-Boun-Timestamp": ts,
            "X-Boun-Event": "courses.deltas",
        },
    )
    assert res.status_code == 200
    assert res.json()["touched_courses"] == 1
    pending = test_db.query(models.SyncState).filter(models.SyncState.feed_name == "meili_pending").first()
    assert pending is not None
    pending_data = json.loads(pending.last_cursor)
    assert len(pending_data["upsert"]) == 1


def test_webhook_lock_contention_returns_503_with_retry_after(client, monkeypatch):
    from app import main as main_module

    secret = "lock_secret"
    monkeypatch.setenv("WEBHOOK_SECRET", secret)
    monkeypatch.setattr(
        main_module,
        "_acquire_pg_advisory_xact_lock",
        lambda db, timeout_seconds=3.0: (_ for _ in ()).throw(main_module._WebhookLockContentionError("busy")),
    )

    payload = {"event": "scrape.summary", "run_id": "r1", "status": "completed"}
    raw_bytes = json.dumps(payload).encode("utf-8")
    ts = datetime.now(UTC).isoformat()
    sig = _sign_webhook(secret, ts, "scrape.summary", raw_bytes)

    res = client.post(
        "/v1/webhooks/scraper",
        content=raw_bytes,
        headers={
            "Content-Type": "application/json",
            "X-Boun-Signature": sig,
            "X-Boun-Timestamp": ts,
            "X-Boun-Event": "scrape.summary",
        },
    )
    assert res.status_code == 503
    assert res.headers.get("retry-after") == "5"


def test_system_status_degraded_on_failed_upstream_run(client, test_db):
    now_iso = datetime.now(UTC).isoformat()
    test_db.merge(models.SyncState(feed_name="upstream_run", last_cursor=now_iso))
    test_db.merge(
        models.SyncState(
            feed_name="upstream_run_meta",
            last_cursor=json.dumps({"run_id": "r-fail", "status": "failed", "total_courses": 0}),
        )
    )
    test_db.commit()

    res = client.get("/v1/system/status")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "degraded"
    assert data["is_stale"] is True
    assert data["upstream_run"]["run_id"] == "r-fail"
    assert data["upstream_run"]["status"] == "failed"


def test_enrichment_fetchers_and_no_empty_catalog_shells(test_db):
    # Empty hash-only catalog payload must NOT create an empty CourseCatalog shell
    res_empty = upsert_course_catalog(test_db, "CMPE 300", {"catalog_hash": "abc123"})
    assert res_empty is None
    assert test_db.query(models.CourseCatalog).filter(models.CourseCatalog.course_code == "CMPE 300").first() is None

    # description_changed + syllabus_changed without inline text call fetchers
    deltas = [
        {
            "change_type": "added",
            "term": "2026/2027-1",
            "department": "CMPE",
            "course_code": "CMPE 300",
            "section": "01",
            "timestamp": "2026-09-23T18:00:00Z",
            "new_value": {"course_name": "ANALYSIS OF ALGORITHMS", "credits": 3, "ects": 6, "slots": []},
        },
        {
            "change_type": "description_changed",
            "term": "2026/2027-1",
            "department": "CMPE",
            "course_code": "CMPE 300",
            "section": "01",
            "timestamp": "2026-09-23T18:01:00Z",
            "new_value": {"desc_url": "https://boun.edu.tr/desc"},
        },
        {
            "change_type": "syllabus_changed",
            "term": "2026/2027-1",
            "department": "CMPE",
            "course_code": "CMPE 300",
            "section": "01",
            "timestamp": "2026-09-23T18:02:00Z",
            "new_value": {"syllabus_url": "https://boun.edu.tr/syl.pdf", "syllabus_hash": "h1"},
        },
    ]
    touched = apply_deltas_batch(
        test_db,
        deltas,
        meili_index=None,
        catalog_fetcher=lambda code: {"en_text": "Algorithms catalog description"},
        syllabus_fetcher=lambda term, code, sec: "Week 1: Asymptotics",
    )
    assert len(touched) == 1
    cat = test_db.query(models.CourseCatalog).filter(models.CourseCatalog.course_code == "CMPE 300").first()
    assert cat is not None
    assert "Algorithms catalog description" in (cat.canonical_text or "")
    course = test_db.query(models.Course).filter(models.Course.course_code == "CMPE 300").first()
    assert course.syllabus_text == "Week 1: Asymptotics"
    assert course.has_syllabus is True


def test_ensure_schema_columns_skips_pg_create_all(monkeypatch):
    from app import sync as sync_module

    fake_engine = MagicMock()
    fake_engine.dialect.name = "postgresql"
    fake_inspector = MagicMock()
    fake_inspector.has_table.return_value = False
    monkeypatch.setattr(sync_module, "sa_inspect", lambda eng: fake_inspector)
    create_all_spy = MagicMock()
    monkeypatch.setattr(sync_module.models.Base.metadata, "create_all", create_all_spy)

    ensure_schema_columns(fake_engine)
    create_all_spy.assert_not_called()


def test_system_sync_status(client, test_db):
    # Add sample term and course
    term = models.Term(id="2026/2027-1", academic_year="2026/2027", semester_num=1)
    test_db.add(term)
    dept = models.Department(kisaadi="CMPE", bolum="Computer Engineering")
    test_db.add(dept)
    test_db.commit()

    response = client.get("/v1/system/sync-status")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert data["service"] == "boun-archive"
    assert data["database"]["total_terms"] == 1
    assert data["database"]["total_departments"] == 1
    assert data["database"]["latest_term"] == "2026/2027-1"


def test_desc_url_clobber_guard_and_section_param_normalization(test_db):
    """DESCRIPTION_CHANGED never clobbers coursedescription.asp desc_url, and §ion= is normalized on ingest."""
    deltas = [
        {
            "change_type": "added",
            "term": "2026/2027-1",
            "department": "MIS",
            "course_code": "MIS 251",
            "section": "01",
            "timestamp": "2026-12-10T10:00:00Z",
            "new_value": {
                "course_name": "BUSINESS APPLICATION DEVELOPMENT",
                "desc_url": "https://registration.bogazici.edu.tr/scripts/coursedescription.asp?course=MIS+251\u00a7ion=01&term=2026/2027-1",
                "slots": [],
            },
        },
        {
            "change_type": "description_changed",
            "term": "2026/2027-1",
            "department": "MIS",
            "course_code": "MIS 251",
            "section": "01",
            "timestamp": "2026-12-10T10:01:00Z",
            "new_value": {
                "description_link_url": "https://bogazici.edu.tr/tr/pages/lisansustu-programlari/302",
                "en_text": "Official catalog summary for MIS 251",
                "tr_url": "https://bogazici.edu.tr/tr/pages/lisansustu-programlari/302",
            },
        },
        {
            "change_type": "added",
            "term": "2026/2027-1",
            "department": "MIS",
            "course_code": "MIS 252",
            "section": "01",
            "timestamp": "2026-12-10T10:02:00Z",
            "new_value": {
                "course_name": "NO INITIAL DESC",
                "slots": [],
            },
        },
        {
            "change_type": "description_changed",
            "term": "2026/2027-1",
            "department": "MIS",
            "course_code": "MIS 252",
            "section": "01",
            "timestamp": "2026-12-10T10:03:00Z",
            "new_value": {
                "description_link_url": "https://bogazici.edu.tr/tr/pages/lisans-programlari/302",
            },
        },
    ]

    apply_deltas_batch(test_db, deltas, meili_index=None)

    mis251 = test_db.query(models.Course).filter(models.Course.course_code == "MIS 251").first()
    assert mis251.desc_url == (
        "https://registration.bogazici.edu.tr/scripts/coursedescription.asp?course=MIS+251&section=01&term=2026/2027-1"
    )
    cat = test_db.query(models.CourseCatalog).filter(models.CourseCatalog.course_code == "MIS 251").first()
    assert cat is not None
    assert cat.tr_url == "https://bogazici.edu.tr/tr/pages/lisansustu-programlari/302"

    # When Course.desc_url was empty, description_link_url still populates it cleanly
    mis252 = test_db.query(models.Course).filter(models.Course.course_code == "MIS 252").first()
    assert mis252.desc_url == "https://bogazici.edu.tr/tr/pages/lisans-programlari/302"

    # Percent-encoded %C2%A7ion= is also normalized on ingest
    from app.sync import normalize_desc_url

    assert normalize_desc_url(
        "https://registration.bogazici.edu.tr/scripts/coursedescription.asp?course=CMPE150%C2%A7ion=01"
    ) == "https://registration.bogazici.edu.tr/scripts/coursedescription.asp?course=CMPE150&section=01"


def test_course_change_deduplicates_utc_timestamp_formats(test_db):
    """Webhook (+00:00 / offset) and feed (Z) variants of the same delta produce one CourseChange row."""
    base_event = {
        "change_type": "modified",
        "term": "2026/2027-1",
        "department": "CMPE",
        "course_code": "CMPE 150",
        "section": "01",
        "new_value": {"course_name": "INTRO", "slots": []},
    }
    apply_deltas_batch(
        test_db,
        [
            {**base_event, "timestamp": "2026-12-10T12:58:01+00:00"},
            {**base_event, "timestamp": "2026-12-10T12:58:01Z"},
            {**base_event, "timestamp": "2026-12-10T15:58:01+03:00"},
        ],
        meili_index=None,
    )
    rows = test_db.query(models.CourseChange).filter(models.CourseChange.course_code == "CMPE 150").all()
    assert len(rows) == 1
    assert rows[0].timestamp == "2026-12-10T12:58:01Z"


def test_ensure_room_strips_trailing_dots_and_rejects_punctuation_placeholders(test_db):
    """ensure_room strips trailing dots (ATA SEM. -> ATA SEM) and rejects bare '.' placeholders."""
    from app.sync import ensure_room

    cache: dict[str, int] = {}
    id1 = ensure_room(test_db, "ATA SEM.", cache)
    id2 = ensure_room(test_db, "ATA SEM", cache)
    assert id1 is not None
    assert id1 == id2

    assert ensure_room(test_db, ".", cache) is None
    assert ensure_room(test_db, "...", cache) is None
    assert ensure_room(test_db, "---", cache) is None
    assert ensure_room(test_db, "TBA.", cache) is None

    # Internal dots remain intact
    id_internal = ensure_room(test_db, "G.204", cache)
    assert id_internal is not None

    # End-to-end course ingestion with MATH324.01 room="." stores NULL room_id
    apply_deltas_batch(
        test_db,
        [
            {
                "change_type": "added",
                "term": "2026/2027-1",
                "department": "MATH",
                "course_code": "MATH 324",
                "section": "01",
                "timestamp": "2026-12-10T13:00:00Z",
                "new_value": {
                    "course_name": "TOPOLOGY",
                    "slots": [
                        {"day": "M", "hour": 1, "room": "."},
                        {"day": "W", "hour": 2, "room": "ATA SEM."},
                    ],
                },
            }
        ],
        meili_index=None,
    )
    rooms = sorted(r.name for r in test_db.query(models.Room).all())
    assert rooms == ["ATA SEM", "G.204"]
    course = test_db.query(models.Course).filter(models.Course.course_code == "MATH 324").first()
    slot_rooms = [(s.day_code, s.room.name if s.room else None) for s in course.slots]
    assert slot_rooms == [("M", None), ("W", "ATA SEM")]
