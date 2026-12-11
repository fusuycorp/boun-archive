import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from app.database import Base
from app.models import Course, CourseSlot, Department, SyncState, Term
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from scripts.sync_from_scraper import (
    ScraperClient,
    _fetch_upstream_term_runs,
    _reconcile_term_offerings,
    _wait_for_pg_readiness,
    backfill_term,
    run_sync_cycle,
    sync_deltas_feed,
    sync_terms_and_new_offerings,
    sync_upstream_run_metadata,
)


def test_sync_2026_term_ingestion():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    mock_client = MagicMock(spec=ScraperClient)
    # Mock scraper terms
    def mock_get(path, params=None):
        if path == "terms":
            return ["2026/2027-1", "2025/2026-3"]
        if "2026-2027-1" in path or "2026%2F2027-1" in path or (params and params.get("term") == "2026/2027-1"):
            return [
                {
                    "term": "2026/2027-1",
                    "department": "AD",
                    "course_code": "AD  211",
                    "section": "01",
                    "course_name": "FINANCIAL ACCOUNTING FOR ECONOMISTS",
                    "instructor": "FATİH F.YILMAZ",
                    "credits": 3.0,
                    "ects": 4.0,
                    "delivery_method": "Standard",
                    "slots": [
                        {
                            "day": "M",
                            "hour": "3",
                            "room": "M 1171",
                            "slot_title": "FINANCIAL ACCOUNTING FOR ECONOMISTS",
                            "instructor": "FATİH F.YILMAZ"
                        },
                        {
                            "day": "M",
                            "hour": "4",
                            "room": "M 1171",
                            "slot_title": "FINANCIAL ACCOUNTING FOR ECONOMISTS",
                            "instructor": "FATİH F.YILMAZ"
                        }
                    ]
                },
                {
                    "term": "2026/2027-1",
                    "department": "CMPE",
                    "course_code": "CMPE 150",
                    "section": "01",
                    "course_name": "INTRODUCTION TO COMPUTING",
                    "instructor": "SUZAN ÜSKÜDARLI",
                    "credits": 3.0,
                    "ects": 6.0,
                    "delivery_method": "Standard",
                    "slots": [
                        {
                            "day": "Th",
                            "hour": "5",
                            "room": "NH 101",
                            "slot_title": "INTRODUCTION TO COMPUTING",
                            "instructor": "SUZAN ÜSKÜDARLI"
                        }
                    ]
                }
            ]
        return []

    mock_client.get.side_effect = mock_get

    mock_meili = MagicMock()

    synced_count = sync_terms_and_new_offerings(session, mock_client, meili_index=mock_meili)
    assert synced_count == 2

    # Verify Term was inserted
    term = session.query(Term).filter(Term.id == "2026/2027-1").first()
    assert term is not None
    assert term.academic_year == "2026/2027"
    assert term.semester_num == 1

    # Verify Courses were inserted
    courses = session.query(Course).filter(Course.term_id == "2026/2027-1").all()
    assert len(courses) == 2

    ad211 = session.query(Course).filter(Course.course_code == "AD 211").first()
    assert ad211 is not None
    assert ad211.title == "FINANCIAL ACCOUNTING FOR ECONOMISTS"
    assert ad211.instructor.full_name == "FATİH F.YILMAZ"
    assert len(ad211.slots) == 2
    assert ad211.slots[0].day_code == "M"
    assert ad211.slots[0].slot_hour == 3
    assert ad211.slots[0].room.name == "M 1171"

    # Verify Meilisearch sync was invoked
    assert mock_meili.add_documents.called
    docs = mock_meili.add_documents.call_args[0][0]
    assert len(docs) == 2
    assert docs[0]["term"] == "2026/2027-1"
    assert docs[0]["course_code"] == "AD 211"


def _make_course_payloads(term_id, dept, codes):
    return [
        {
            "term": term_id,
            "department": dept,
            "course_code": code,
            "section": "01",
            "course_name": f"{code} TITLE",
            "instructor": "TEST INSTRUCTOR",
            "credits": 3.0,
            "ects": 5.0,
            "delivery_method": "",
            "slots": [],
        }
        for code in codes
    ]


def test_partial_term_reconciliation_backfill():
    """A term already partially ingested locally is re-backfilled when its local
    course count trails the latest completed upstream scrape run."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    # Seed the term with a partial snapshot (1 course already ingested).
    session.add(Term(id="2026/2027-1", academic_year="2026/2027", semester_num=1))
    session.add(
        Course(
            term_id="2026/2027-1",
            dept_kisaadi="AD",
            course_code="AD 211",
            section="01",
            title="EARLY SNAPSHOT COURSE",
        )
    )
    session.commit()

    mock_client = MagicMock(spec=ScraperClient)
    full_catalog = _make_course_payloads(
        "2026/2027-1", "AD", ["AD 211", "AD 212", "AD 213", "AD 214", "AD 215"]
    )

    def mock_get(path, params=None):
        if path == "terms":
            return ["2026/2027-1"]
        if path == "feeds/runs":
            return [
                {
                    "term": "2026/2027-1",
                    "status": "completed",
                    "total_courses": 5,
                    "started_at": "2026-08-31T19:26:01+00:00",
                }
            ]
        if "2026-2027-1" in path or (params and params.get("term") == "2026/2027-1"):
            return full_catalog
        return []

    mock_client.get.side_effect = mock_get
    mock_meili = MagicMock()

    synced_count = sync_terms_and_new_offerings(session, mock_client, meili_index=mock_meili)

    # All 5 upstream courses should now be present (1 seeded + 4 new upserts,
    # with the seeded AD 211 refreshed in place rather than duplicated).
    courses = session.query(Course).filter(Course.term_id == "2026/2027-1").all()
    assert len(courses) == 5
    assert synced_count == 5

    ad211 = session.query(Course).filter(Course.course_code == "AD 211").first()
    assert ad211.title == "AD 211 TITLE"


def test_fetch_upstream_term_runs_uses_latest_completed_run():
    """_fetch_upstream_term_runs keeps the newest completed run per term."""
    client = MagicMock(spec=ScraperClient)
    client.get.return_value = [
        {"term": "2026/2027-1", "status": "completed", "total_courses": 90,
         "started_at": "2026-08-30T13:02:42+00:00"},
        {"term": "2026/2027-1", "status": "completed", "total_courses": 3053,
         "started_at": "2026-08-31T18:03:01+00:00"},
        {"term": "2026/2027-1", "status": "completed", "total_courses": 2910,
         "started_at": "2026-08-31T19:26:01+00:00"},
        {"term": "2026/2027-1", "status": "running", "total_courses": 100,
         "started_at": "2026-09-01T00:00:00+00:00"},
        {"term": "2025/2026-3", "status": "completed", "total_courses": 239,
         "started_at": "2026-08-31T18:02:00+00:00"},
    ]
    runs = _fetch_upstream_term_runs(client)
    assert runs["2026/2027-1"] == {"total": 2910, "started_at": "2026-08-31T19:26:01+00:00"}
    assert runs["2025/2026-3"] == {"total": 239, "started_at": "2026-08-31T18:02:00+00:00"}
    # In-flight runs are ignored until they complete.
    assert runs["2026/2027-1"]["total"] != 100


def test_reconciliation_runs_at_most_once_per_upstream_run():
    """A term already reconciled against the latest completed upstream run is
    not re-backfilled on subsequent boots even if its local count permanently
    trails upstream; a newer completed run re-triggers reconciliation."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    session.add(Term(id="2026/2027-1", academic_year="2026/2027", semester_num=1))
    session.add(
        Course(
            term_id="2026/2027-1",
            dept_kisaadi="AD",
            course_code="AD 211",
            section="01",
            title="EARLY SNAPSHOT COURSE",
        )
    )
    session.commit()

    # Upstream claims 5 courses but its export only yields 3: a permanent
    # count mismatch the local DB can never converge.
    full_catalog = _make_course_payloads("2026/2027-1", "AD", ["AD 211", "AD 212", "AD 213"])
    run_started_at = "2026-08-31T19:26:01+00:00"

    def make_mock_get(runs_payload):
        def mock_get(path, params=None):
            if path == "terms":
                return ["2026/2027-1"]
            if path == "feeds/runs":
                return runs_payload
            if "2026-2027-1" in path or (params and params.get("term") == "2026/2027-1"):
                return full_catalog
            return []
        return mock_get

    mock_client = MagicMock(spec=ScraperClient)
    mock_client.get.side_effect = make_mock_get([
        {"term": "2026/2027-1", "status": "completed",
         "total_courses": 5, "started_at": run_started_at},
    ])

    def catalog_fetch_count():
        return sum(
            1
            for c in mock_client.get.call_args_list
            if c.args and (c.args[0] == "courses" or "feeds/exports" in c.args[0])
        )

    # Boot 1: term trails upstream -> reconciliation backfill runs and is recorded.
    synced = sync_terms_and_new_offerings(session, mock_client)
    assert synced == 3
    marker = session.query(SyncState).filter(
        SyncState.feed_name == "term_reconciled:2026/2027-1"
    ).first()
    assert marker is not None
    assert marker.last_cursor == run_started_at
    fetches_after_boot1 = catalog_fetch_count()
    assert fetches_after_boot1 > 0

    # Boot 2: same upstream run -> skip, no catalog re-fetch despite 3 < 5.
    synced = sync_terms_and_new_offerings(session, mock_client)
    assert synced == 0
    assert catalog_fetch_count() == fetches_after_boot1

    # Boot 3: a newer completed run appears -> reconcile again and re-record.
    newer_started_at = "2026-09-01T05:00:00+00:00"
    mock_client.get.side_effect = make_mock_get([
        {"term": "2026/2027-1", "status": "completed",
         "total_courses": 5, "started_at": newer_started_at},
    ])
    synced = sync_terms_and_new_offerings(session, mock_client)
    assert synced == 3
    assert catalog_fetch_count() > fetches_after_boot1
    marker = session.query(SyncState).filter(
        SyncState.feed_name == "term_reconciled:2026/2027-1"
    ).first()
    assert marker.last_cursor == newer_started_at


def test_reconcile_never_locks_zero_on_fetch_failure_or_missing_upstream_run():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.add(Term(id="2026/2027-2", academic_year="2026/2027", semester_num=2))
    session.commit()

    failing_client = MagicMock(spec=ScraperClient)
    failing_client.get.side_effect = RuntimeError("502 Bad Gateway")

    # 1. Fetch fails (is_complete=False) -> must NOT write term_reconciled
    _reconcile_term_offerings(
        session,
        failing_client,
        meili_index=None,
        term_id="2026/2027-2",
        upstream_run={"total": 100, "started_at": "2026-10-01T00:00:00Z"},
        dry_run=False,
    )
    assert (
        session.query(SyncState).filter(SyncState.feed_name == "term_reconciled:2026/2027-2").first()
        is None
    )

    # 2. Fetch succeeds with [] but upstream_run is None -> must NOT write term_reconciled
    empty_client = MagicMock(spec=ScraperClient)
    empty_client.get.return_value = []
    _reconcile_term_offerings(
        session,
        empty_client,
        meili_index=None,
        term_id="2026/2027-2",
        upstream_run=None,
        dry_run=False,
    )
    assert (
        session.query(SyncState).filter(SyncState.feed_name == "term_reconciled:2026/2027-2").first()
        is None
    )

    # 3. Fetch succeeds with [] and upstream_run explicitly has total=0 -> marks zero_upstream_offerings
    _reconcile_term_offerings(
        session,
        empty_client,
        meili_index=None,
        term_id="2026/2027-2",
        upstream_run={"total": 0, "started_at": "2026-10-01T00:00:00Z"},
        dry_run=False,
    )
    marker = session.query(SyncState).filter(SyncState.feed_name == "term_reconciled:2026/2027-2").first()
    assert marker is not None
    assert marker.last_cursor == "zero_upstream_offerings"


def test_backfill_term_prune_missing_and_meili_pending_drain():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    session = session_factory()

    client = MagicMock(spec=ScraperClient)
    client.get.return_value = _make_course_payloads("2026/2027-1", "AD", ["AD 211", "AD 212"])
    meili = MagicMock()
    backfill_term(session, client, meili_index=meili, term_id="2026/2027-1", prune_missing=True)
    assert session.query(Course).filter(Course.term_id == "2026/2027-1").count() == 2

    dropped_course = session.query(Course).filter(Course.course_code == "AD 212").first()
    dropped_id = dropped_course.id
    session.add(CourseSlot(course_id=dropped_id, day_code="M", slot_hour=1))
    session.commit()

    # Subsequent full backfill drops AD 212, and Meili fails -> queued into meili_pending
    client.get.return_value = _make_course_payloads("2026/2027-1", "AD", ["AD 211"])
    failing_meili = MagicMock()
    failing_meili.delete_document.side_effect = RuntimeError("Meili timeout")
    backfill_term(session, client, meili_index=failing_meili, term_id="2026/2027-1", prune_missing=True)

    remaining = session.query(Course).filter(Course.term_id == "2026/2027-1").all()
    assert [c.course_code for c in remaining] == ["AD 211"]
    pending = session.query(SyncState).filter(SyncState.feed_name == "meili_pending").first()
    assert pending is not None
    pending_json = json.loads(pending.last_cursor)
    assert dropped_id in pending_json["delete"]

    # Next run_sync_cycle with healthy Meili drains meili_pending
    healthy_meili = MagicMock()
    sync_client = MagicMock(spec=ScraperClient)
    sync_client.get.return_value = []
    args = SimpleNamespace(mode="incremental", term="2026/2027-1", limit=100, dry_run=False)
    run_sync_cycle(session_factory, sync_client, healthy_meili, args)

    healthy_meili.delete_document.assert_called_with(dropped_id)
    session.expire_all()
    drained = json.loads(session.query(SyncState).filter(SyncState.feed_name == "meili_pending").first().last_cursor)
    assert drained == {"upsert": [], "delete": []}


def test_sync_deltas_feed_queues_meili_pending_on_failure():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    client = MagicMock(spec=ScraperClient)
    client.get.return_value = [
        {
            "id": 1,
            "change_type": "added",
            "term": "2026/2027-1",
            "department": "CMPE",
            "course_code": "CMPE 150",
            "section": "01",
            "timestamp": "2026-09-23T18:00:00Z",
            "new_value": {"course_name": "INTRO", "credits": 3, "ects": 6, "slots": []},
        }
    ]
    failing_meili = MagicMock()
    failing_meili.add_documents.side_effect = RuntimeError("Meili down")

    synced = sync_deltas_feed(session, client, meili_index=failing_meili, limit=100)
    assert synced == 1
    deltas_cursor = session.query(SyncState).filter(SyncState.feed_name == "deltas").first()
    assert deltas_cursor is not None
    pending = json.loads(session.query(SyncState).filter(SyncState.feed_name == "meili_pending").first().last_cursor)
    assert len(pending["upsert"]) == 1


def test_sync_upstream_run_metadata_records_failed_head_run():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    client = MagicMock(spec=ScraperClient)
    client.get.return_value = [
        {
            "run_id": "run-fail-2",
            "term": "2026/2027-1",
            "status": "failed",
            "total_courses": 0,
            "error_message": "Portal 503",
            "started_at": "2026-10-02T10:00:00Z",
            "completed_at": "2026-10-02T10:01:00Z",
        },
        {
            "run_id": "run-ok-1",
            "term": "2026/2027-1",
            "status": "completed",
            "total_courses": 2900,
            "started_at": "2026-10-01T10:00:00Z",
            "completed_at": "2026-10-01T10:05:00Z",
        },
    ]

    head = sync_upstream_run_metadata(session, client)
    assert head["run_id"] == "run-fail-2"
    assert session.query(SyncState).filter(SyncState.feed_name == "upstream_run").first().last_cursor == "2026-10-01T10:05:00Z"
    meta = json.loads(session.query(SyncState).filter(SyncState.feed_name == "upstream_run_meta").first().last_cursor)
    assert meta["run_id"] == "run-fail-2"
    assert meta["status"] == "failed"
    assert meta["error_message"] == "Portal 503"


def test_pg_readiness_wait_gate_checks_alembic_and_seed_and_skip_flag(monkeypatch):
    import scripts.sync_from_scraper as sync_script

    fake_engine = MagicMock()
    fake_engine.dialect.name = "postgresql"

    # Without alembic_version -> times out
    monkeypatch.delenv("SKIP_SEED_WAIT", raising=False)
    monkeypatch.setattr(sync_script, "_is_pg_ready", lambda eng, skip: False)
    with pytest.raises(RuntimeError, match="readiness"):
        _wait_for_pg_readiness(fake_engine, timeout_seconds=0, poll_interval=0.01)

    # With SKIP_SEED_WAIT=1 and alembic_version present -> passes immediately
    seen_flags = []
    monkeypatch.setenv("SKIP_SEED_WAIT", "1")
    monkeypatch.setattr(sync_script, "_is_pg_ready", lambda eng, skip: (seen_flags.append(skip), True)[1])
    _wait_for_pg_readiness(fake_engine, timeout_seconds=1, poll_interval=0.01)
    assert seen_flags == [True]


def test_reconcile_prunes_stale_surplus_courses():
    """When local_count > upstream_total, reconciliation runs backfill with prune_missing=True."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    session.add(Term(id="2025/2026-3", academic_year="2025/2026", semester_num=3))
    for code in ("AD 211", "AD 212", "PHYS 201", "PHYS 202"):
        session.add(Course(term_id="2025/2026-3", dept_kisaadi="AD", course_code=code, section="01", title=code))
    session.commit()

    client = MagicMock(spec=ScraperClient)
    upstream_catalog = _make_course_payloads("2025/2026-3", "AD", ["AD 211", "AD 212"])
    client.get.side_effect = lambda path, params=None: (
        ["2025/2026-3"] if path == "terms" else
        [{"term": "2025/2026-3", "status": "completed", "total_courses": 2, "started_at": "2026-12-10T00:00:00Z"}]
        if path == "feeds/runs" else upstream_catalog
    )

    synced = sync_terms_and_new_offerings(session, client)
    assert synced == 2
    remaining = sorted(c.course_code for c in session.query(Course).filter(Course.term_id == "2025/2026-3").all())
    assert remaining == ["AD 211", "AD 212"]


def test_reconcile_self_heals_corrupted_slots_and_fractional_ects():
    """Corrupted/empty placeholder slots trigger reconciliation even if term_reconciled matches, updating fractional ECTS."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    run_ts = "2026-09-23T00:00:00Z"
    session.add(Term(id="2025/2026-2", academic_year="2025/2026", semester_num=2))
    session.add(SyncState(feed_name="term_reconciled:2025/2026-2", last_cursor=run_ts))
    c = Course(
        term_id="2025/2026-2",
        dept_kisaadi="AD",
        course_code="AD 585",
        section="01",
        title="LEGACY STALE ROW",
        ects=7.0,
    )
    session.add(c)
    session.flush()
    session.add_all([
        CourseSlot(course_id=c.id, day_code="", slot_hour=None),
        CourseSlot(course_id=c.id, day_code="S", slot_hour=None),
    ])
    session.commit()

    clean_payload = [
        {
            "term": "2025/2026-2",
            "department": "AD",
            "course_code": "AD 585",
            "section": "01",
            "course_name": "CORPORATE FINANCE",
            "instructor": "STAFF",
            "credits": 3,
            "ects": 7.5,
            "slots": [{"day": "M", "hour": 2, "room": "IB 101"}],
        }
    ]
    client = MagicMock(spec=ScraperClient)
    client.get.side_effect = lambda path, params=None: (
        ["2025/2026-2"] if path == "terms" else
        [{"term": "2025/2026-2", "status": "completed", "total_courses": 1, "started_at": run_ts}]
        if path == "feeds/runs" else clean_payload
    )

    synced_first = sync_terms_and_new_offerings(session, client)
    assert synced_first == 1
    healed = session.query(Course).filter(Course.course_code == "AD 585").first()
    assert healed.ects == 7.5
    assert [(s.day_code, s.slot_hour) for s in healed.slots] == [("M", 2)]

    # Second run sees clean slots + matching count -> does not loop
    synced_second = sync_terms_and_new_offerings(session, client)
    assert synced_second == 0


def test_sync_scraper_departments_resolves_raw_codes_from_csv_and_upstream():
    """_sync_scraper_departments resolves code-only names like AE/CMPE via upstream bolum or departments.csv."""
    from scripts.sync_from_scraper import _sync_scraper_departments

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    # Pre-existing raw code-only row should be upgraded in place
    session.add(Department(kisaadi="CMPE", bolum="CMPE"))
    session.commit()

    client = MagicMock(spec=ScraperClient)
    client.get.return_value = [
        {"code": "CMPE", "name": "CMPE"},
        {"code": "AE", "name": ""},
        {"code": "AD", "bolum": "MANAGEMENT"},
        {"code": "NEWD", "name": "NEWD", "bolum": "NEW DEPARTMENT"},
    ]

    _sync_scraper_departments(session, client, dry_run=False)
    by_code = {d.kisaadi: d.bolum for d in session.query(Department).all()}
    assert by_code["CMPE"] == "COMPUTER ENGINEERING"
    assert by_code["AE"] != "AE"
    assert by_code["AE"] == "SCHOOL OF FOREIGN LANGUAGES"
    assert by_code["AD"] == "MANAGEMENT"
    assert by_code["NEWD"] == "NEW DEPARTMENT"


def test_reconcile_corrupted_slots_never_prunes_historical_courses_and_circuit_breaker():
    """Corrupted-slot reconciliation without upstream_run never prunes historical rows, and >15% drop trips circuit breaker."""
    from scripts.sync_from_scraper import _prune_missing_term_courses

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    session.add(Term(id="2019/2020-1", academic_year="2019/2020", semester_num=1))
    # Seed 60 historical courses across CE (20) and CMPE (40)
    for i in range(40):
        c = Course(term_id="2019/2020-1", dept_kisaadi="CMPE", course_code=f"CMPE{100+i}", section="01", title="T")
        session.add(c)
        session.flush()
        session.add(CourseSlot(course_id=c.id, day_code="", slot_hour=None))
    for i in range(20):
        session.add(Course(term_id="2019/2020-1", dept_kisaadi="CE", course_code=f"CE{200+i}", section="01", title="T"))
    session.commit()

    # Upstream has only 40 CMPE courses and NO upstream_run in /feeds/runs
    upstream_payload = [
        {"term": "2019/2020-1", "department": "CMPE", "course_code": f"CMPE{100+i}", "section": "01", "course_name": "T", "slots": []}
        for i in range(40)
    ]
    client = MagicMock(spec=ScraperClient)
    client.get.side_effect = lambda path, params=None: (
        ["2019/2020-1"] if path == "terms" else ([] if path == "feeds/runs" else upstream_payload)
    )

    sync_terms_and_new_offerings(session, client)
    # All 60 courses (including 20 CE courses) MUST survive, while empty placeholder slots are cleaned
    assert session.query(Course).filter(Course.term_id == "2019/2020-1").count() == 60
    assert session.query(CourseSlot).count() == 0

    # Direct _prune_missing_term_courses with 33% drop (20/60) trips catastrophic-drop circuit breaker
    incoming_only_cmpe = {("CMPE", f"CMPE{100+i}", "01") for i in range(40)}
    pruned = _prune_missing_term_courses(session, "2019/2020-1", incoming_only_cmpe)
    assert pruned == set()
    assert session.query(Course).filter(Course.term_id == "2019/2020-1").count() == 60

