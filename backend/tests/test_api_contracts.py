from fastapi.testclient import TestClient


def test_health_endpoint(client: TestClient):
    """GET /health -> 200 {'status': 'healthy'}"""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}


def test_terms_contract(client: TestClient):
    """GET /v1/terms -> 200 list of terms"""
    response = client.get("/v1/terms")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) >= 1
    term = data[0]
    assert "id" in term
    assert "academic_year" in term
    assert "semester_num" in term
    assert "has_schedule_slots" in term
    assert "has_assigned_rooms" in term
    assert term["id"] == "2024-2025-1"
    assert term["has_schedule_slots"] is True
    assert term["has_assigned_rooms"] is True


def test_departments_contract(client: TestClient):
    """GET /v1/departments -> 200 list of departments"""
    response = client.get("/v1/departments")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) >= 1
    dept = data[0]
    assert "kisaadi" in dept
    assert "bolum" in dept
    assert dept["kisaadi"] == "CMPE"


def test_system_status_contract(client: TestClient):
    """GET /v1/system/status -> 200 schema"""
    response = client.get("/v1/system/status")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, dict)
    assert "status" in data
    assert "last_scraped_at" in data
    assert "last_sync_at" in data
    assert "latest_scrape_time" in data
    assert "is_stale" in data
    assert "feeds" in data
    assert isinstance(data["feeds"], dict)


def test_facets_contract(client: TestClient):
    """GET /v1/facets -> 200 facets dictionary"""
    response = client.get("/v1/facets")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, dict)
    assert "term" in data
    assert "dept_code" in data
    assert isinstance(data["term"], dict)
    assert isinstance(data["dept_code"], dict)


def test_search_contract(client: TestClient):
    """GET /v1/search?limit=5 -> 200 hits dictionary"""
    response = client.get("/v1/search?limit=5")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, dict)
    assert "hits" in data
    assert isinstance(data["hits"], list)
    assert len(data["hits"]) >= 1
    assert "limit" in data
    assert data["limit"] == 5
    assert "offset" in data
    assert ("estimatedTotalHits" in data) or ("totalHits" in data)
    
    first_hit = data["hits"][0]
    assert "slots" in first_hit
    assert "instructor_id" in first_hit
    assert isinstance(first_hit["slots"], list)
    assert len(first_hit["slots"]) >= 1
    assert first_hit["slots"][0]["day_code"] == "M"
    assert first_hit["slots"][0]["room_name"] == "NH101"

    # Test search query with spaces
    res_space = client.get("/v1/search?q=CMPE%20150")
    assert res_space.status_code == 200
    assert len(res_space.json()["hits"]) >= 1

    # Test search query without spaces
    res_nospace = client.get("/v1/search?q=CMPE150")
    assert res_nospace.status_code == 200
    assert len(res_nospace.json()["hits"]) >= 1


def test_course_detail_contract(client: TestClient):
    """GET /v1/courses/{course_id} -> 200 course object"""
    response = client.get("/v1/courses/1")
    assert response.status_code == 200
    data = response.json()
    assert data["id"] == 1
    assert data["course_code"] == "CMPE 150"
    assert data["term_id"] == "2024-2025-1"


def test_course_history_contract(client: TestClient):
    """GET /v1/courses/history/{course_code} -> 200 history array"""
    response = client.get("/v1/courses/history/CMPE%20150")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) >= 1
    assert data[0]["term_id"] == "2024-2025-1"
    assert data[0]["title"] == "Introduction to Computing"


def test_course_quota_contract(client: TestClient):
    """GET /v1/courses/{course_code}/quota -> 200 quota array"""
    response = client.get("/v1/courses/CMPE%20150/quota")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) >= 1
    assert data[0]["course_code"] == "CMPE 150"


def test_course_changes_contract(client: TestClient):
    """GET /v1/courses/{course_code}/changes -> 200 changes array"""
    response = client.get("/v1/courses/CMPE%20150/changes")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) >= 1
    assert data[0]["course_code"] == "CMPE 150"


def test_instructors_contract(client: TestClient):
    """GET /v1/instructors -> 200 list of instructors"""
    response = client.get("/v1/instructors")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) >= 1
    assert data[0]["full_name"] == "Albert Long"


def test_department_evolution_contract(client: TestClient):
    """GET /v1/analytics/macro/departments-evolution -> 200 with years and departments"""
    response = client.get("/v1/analytics/macro/departments-evolution")
    assert response.status_code == 200
    data = response.json()
    assert "years" in data
    assert "departments" in data
    assert isinstance(data["years"], list)
    assert isinstance(data["departments"], dict)
    assert "CMPE" in data["departments"]


def test_scheduling_heatmap_contract(client: TestClient):
    """GET /v1/analytics/macro/scheduling-heatmap -> 200 list of slots and counts"""
    response = client.get("/v1/analytics/macro/scheduling-heatmap")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) >= 1
    assert "day_code" in data[0]
    assert "count" in data[0]


def test_course_quota_latest_deduplication(client: TestClient):
    """Verify get_course_quota with history=False only returns the latest snapshot per section/department."""
    from app import models

    from tests.conftest import TestingSessionLocal

    # Insert an older snapshot for the same section & department
    with TestingSessionLocal() as db:
        older_snapshot = models.QuotaSnapshot(
            id=999,
            term_id="2024-2025-1",
            course_code="CMPE 150",
            section="01",
            department="CMPE",
            status="Open",
            quota="50",
            current="40",
            quota_numeric=50,
            current_numeric=40,
            available=10,
            captured_at="2026-08-20T12:00:00Z"
        )
        db.add(older_snapshot)
        db.commit()

    # Query without history -> should return only 1 latest snapshot with current_numeric == 45
    response = client.get("/v1/courses/CMPE%20150/quota")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["current_numeric"] == 45
    assert data[0]["captured_at"] == "2026-08-28T12:00:00Z"

    # Query with history=true -> should return both snapshots
    hist_response = client.get("/v1/courses/CMPE%20150/quota?history=true")
    assert hist_response.status_code == 200
    hist_data = hist_response.json()
    assert len(hist_data) == 2


def test_search_zero_hits_meili_returns_empty_directly(client: TestClient):
    """Verify that when Meilisearch returns 0 hits, the endpoint returns hits: [] directly without fallback."""
    from unittest.mock import MagicMock, patch

    import app.main as main_module

    mock_index = MagicMock()
    mock_index.search.return_value = {
        "hits": [],
        "offset": 0,
        "limit": 20,
        "totalHits": 0,
        "facetDistribution": {}
    }

    with patch.object(main_module.MEILI_CLIENT, "index", return_value=mock_index), \
         patch.object(main_module, "_search_courses_from_db") as mock_db_search:
        
        response = client.get("/v1/search?q=NONEXISTENT_COURSE")
        assert response.status_code == 200
        data = response.json()
        assert data["hits"] == []
        assert data["totalHits"] == 0
        mock_db_search.assert_not_called()


def test_search_exception_meili_falls_back_to_db(client: TestClient):
    """Verify that when Meilisearch raises an exception, the endpoint falls back to DB search."""
    from unittest.mock import MagicMock, patch

    import app.main as main_module

    mock_index = MagicMock()
    mock_index.search.side_effect = Exception("Meilisearch connection error")

    with patch.object(main_module.MEILI_CLIENT, "index", return_value=mock_index), \
         patch.object(main_module, "_search_courses_from_db", return_value={"hits": [{"id": 1, "course_code": "CMPE 150"}], "totalHits": 1}) as mock_db_search:
        
        response = client.get("/v1/search?q=CMPE")
        assert response.status_code == 200
        data = response.json()
        assert len(data["hits"]) == 1
        mock_db_search.assert_called_once()


def test_compact_catalog_join_in_db_search_and_meili_chunks(client: TestClient):
    """Catalog rows keyed as 'CMPE150' attach to 'CMPE 150' in both DB search and Meili doc build."""
    from unittest.mock import MagicMock

    from app import models
    from app.sync import _build_meili_document, _load_catalog_text_map

    from scripts.sync_meilisearch import _push_course_chunks
    from tests.conftest import TestingSessionLocal

    with TestingSessionLocal() as db:
        db.merge(
            models.CourseCatalog(
                course_code="CMPE150",
                canonical_text="UniqueCatalogTokenForCompactJoin",
            )
        )
        db.commit()
        course = db.query(models.Course).filter(models.Course.course_code == "CMPE 150").first()
        cat_map = _load_catalog_text_map([course])
        assert cat_map.get("CMPE 150") == "UniqueCatalogTokenForCompactJoin"
        doc = _build_meili_document(course, cat_map)
        assert doc["catalog_text"] == "UniqueCatalogTokenForCompactJoin"

        fake_index = MagicMock()
        _push_course_chunks(MagicMock(), fake_index, db)
        pushed_docs = fake_index.add_documents.call_args[0][0]
        cmpe_doc = next(d for d in pushed_docs if d["course_code"] == "CMPE 150")
        assert cmpe_doc["catalog_text"] == "UniqueCatalogTokenForCompactJoin"

    # DB search matches UniqueCatalogTokenForCompactJoin via compact CourseCatalog join
    from unittest.mock import patch

    import app.main as main_module

    failing_index = MagicMock()
    failing_index.search.side_effect = RuntimeError("force db fallback")
    with patch.object(main_module.MEILI_CLIENT, "index", return_value=failing_index):
        res = client.get("/v1/search?q=UniqueCatalogTokenForCompactJoin")
        assert res.status_code == 200
        hits = res.json()["hits"]
        assert any(h["course_code"] == "CMPE 150" for h in hits)


def test_meili_boot_lock_skips_when_held_and_handles_outage(monkeypatch):
    from unittest.mock import MagicMock

    import app.main as main_module

    # When another worker holds the boot lock, Meilisearch configuration is skipped
    meili_spy = MagicMock()
    monkeypatch.setattr(main_module, "MEILI_CLIENT", meili_spy)
    monkeypatch.setattr(main_module, "_acquire_meili_boot_lock", lambda: (None, False))
    main_module._init_meilisearch_on_boot()
    meili_spy.create_index.assert_not_called()

    # When lock is acquired and Meilisearch raises, startup does not crash and releases lock
    released = []
    fake_conn = object()
    monkeypatch.setattr(main_module, "_acquire_meili_boot_lock", lambda: (fake_conn, True))
    monkeypatch.setattr(main_module, "_release_meili_boot_lock", lambda conn: released.append(conn))
    meili_spy.create_index.side_effect = RuntimeError("Meili offline")
    meili_spy.index.side_effect = RuntimeError("Meili offline")
    main_module._init_meilisearch_on_boot()
    assert released == [fake_conn]


def test_terms_slot_and_room_availability_flags(client: TestClient, db_session):
    """GET /v1/terms exposes accurate has_schedule_slots and has_assigned_rooms flags."""
    from app import models

    extra_terms = [
        models.Term(id="2026/2027-3", academic_year="2026/2027", semester_num=3),
        models.Term(id="2026/2027-2", academic_year="2026/2027", semester_num=2),
        models.Term(id="2026/2027-1", academic_year="2026/2027", semester_num=1),
    ]
    c_unassigned = models.Course(
        term_id="2026/2027-3",
        dept_kisaadi="CMPE",
        course_code="FLAG 301",
        section="01",
        title="No Room Slot",
    )
    c_placeholder = models.Course(
        term_id="2026/2027-2",
        dept_kisaadi="CMPE",
        course_code="FLAG 201",
        section="01",
        title="Empty Placeholder Slot",
    )
    c_assigned = models.Course(
        term_id="2026/2027-1",
        dept_kisaadi="CMPE",
        course_code="FLAG 101",
        section="01",
        title="Assigned Room Slot",
    )
    db_session.add_all(extra_terms + [c_unassigned, c_placeholder, c_assigned])
    db_session.flush()
    db_session.add_all([
        models.CourseSlot(course_id=c_unassigned.id, day_code="M", slot_hour=2, room_id=None),
        models.CourseSlot(course_id=c_placeholder.id, day_code="", slot_hour=None, room_id=1),
        models.CourseSlot(course_id=c_assigned.id, day_code="T", slot_hour=3, room_id=1),
    ])
    db_session.commit()

    try:
        res = client.get("/v1/terms")
        assert res.status_code == 200
        by_id = {t["id"]: t for t in res.json()}
        assert by_id["2026/2027-3"]["has_schedule_slots"] is True
        assert by_id["2026/2027-3"]["has_assigned_rooms"] is False
        assert by_id["2026/2027-2"]["has_schedule_slots"] is False
        assert by_id["2026/2027-2"]["has_assigned_rooms"] is False
        assert by_id["2026/2027-1"]["has_schedule_slots"] is True
        assert by_id["2026/2027-1"]["has_assigned_rooms"] is True
    finally:
        for cid in (c_unassigned.id, c_placeholder.id, c_assigned.id):
            db_session.query(models.CourseSlot).filter(models.CourseSlot.course_id == cid).delete()
            db_session.query(models.Course).filter(models.Course.id == cid).delete()
        db_session.query(models.Term).filter(
            models.Term.id.in_(["2026/2027-3", "2026/2027-2", "2026/2027-1"])
        ).delete(synchronize_session=False)
        db_session.commit()


def test_desc_url_section_corruption_repaired_in_api(client: TestClient, db_session):
    """Corrupted §ion= / %C2%A7ion= desc_urls are defensively repaired to &section= on API read."""
    from app import models

    c1 = models.Course(
        term_id="2024-2025-1",
        dept_kisaadi="CMPE",
        course_code="DESC 101",
        section="01",
        title="Corrupted Desc Section",
        desc_url="https://registration.bogazici.edu.tr/scripts/coursedescription.asp?course=DESC101\u00a7ion=01&term=2024/2025-1",
    )
    c2 = models.Course(
        term_id="2024-2025-1",
        dept_kisaadi="CMPE",
        course_code="DESC 101",
        section="02",
        title="Percent Corrupted Desc Section",
        desc_url="https://registration.bogazici.edu.tr/scripts/coursedescription.asp?course=DESC101%C2%A7ion=02&term=2024/2025-1",
    )
    db_session.add_all([c1, c2])
    db_session.commit()

    try:
        detail = client.get(f"/v1/courses/{c1.id}")
        assert detail.status_code == 200
        assert detail.json()["desc_url"] == (
            "https://registration.bogazici.edu.tr/scripts/coursedescription.asp?course=DESC101&section=01&term=2024/2025-1"
        )

        syl = client.get(f"/v1/courses/{c2.id}/syllabus-text")
        assert syl.status_code == 200
        assert syl.json()["desc_url"] == (
            "https://registration.bogazici.edu.tr/scripts/coursedescription.asp?course=DESC101&section=02&term=2024/2025-1"
        )

        hist = client.get("/v1/courses/history/DESC%20101")
        assert hist.status_code == 200
        urls = {row["section"]: row["desc_url"] for row in hist.json()}
        assert urls["01"].endswith("course=DESC101&section=01&term=2024/2025-1")
        assert urls["02"].endswith("course=DESC101&section=02&term=2024/2025-1")
    finally:
        db_session.query(models.Course).filter(models.Course.id.in_([c1.id, c2.id])).delete(
            synchronize_session=False
        )
        db_session.commit()
