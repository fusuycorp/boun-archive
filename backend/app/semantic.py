import re
import urllib.parse
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from .sync import normalize_session_type

ISTANBUL_TZ = ZoneInfo("Europe/Istanbul")
_TERM_ID_RE = re.compile(r"^(\d{4})(?:-(\d{4}))?-([123])$")

DAY_ICAL_MAP = {
    "M": "MO",
    "T": "TU",
    "W": "WE",
    "Th": "TH",
    "F": "FR",
    "St": "SA",
    "Su": "SU",
}

DAY_OFFSET_MAP = {
    "M": 0,
    "T": 1,
    "W": 2,
    "Th": 3,
    "F": 4,
    "St": 5,
    "Su": 6,
}

DEFAULT_BASE_URL = "https://bountools.com"

_SESSION_LABELS: dict[str, str] = {
    "class": "Class",
    "ps": "P.S.",
    "lab": "Lab",
}

_DAY_JSONLD_MAP: dict[str, str] = {
    "M": "https://schema.org/Monday",
    "T": "https://schema.org/Tuesday",
    "W": "https://schema.org/Wednesday",
    "Th": "https://schema.org/Thursday",
    "F": "https://schema.org/Friday",
    "St": "https://schema.org/Saturday",
    "Su": "https://schema.org/Sunday",
}


def _resolve_slot_session_type(slot: dict[str, Any], course_title: str | None = None) -> str:
    return normalize_session_type(
        slot.get("session_type"),
        slot.get("slot_title") or slot.get("title"),
        course_title,
    )


def _boun_org_jsonld(base_url: str = DEFAULT_BASE_URL) -> dict[str, Any]:
    clean_base = base_url.rstrip("/")
    return {
        "@type": "CollegeOrUniversity",
        "@id": f"{clean_base}/#organization",
        "name": "Boğaziçi University",
        "alternateName": "Bogazici Universitesi",
        "url": "https://bogazici.edu.tr",
        "sameAs": "https://www.wikidata.org/wiki/Q853512",
    }


BOUN_ORG_JSONLD = _boun_org_jsonld()

def course_history_to_json_ld(
    course_code: str,
    history: list[dict[str, Any]],
    base_url: str = DEFAULT_BASE_URL
) -> dict[str, Any]:
    clean_base = base_url.rstrip("/")
    org = _boun_org_jsonld(clean_base)
    latest = history[0] if history else {}
    title = latest.get("title") or course_code
    dept_code = course_code.split()[0] if " " in course_code else ""
    credits = latest.get("credits")
    ects = latest.get("ects")

    instances = []
    for item in history:
        term_id = item.get("term_id", "")
        (start_yr, start_mo, start_day), _ = _resolve_semester_bounds(term_id)
        sec = item.get("section") or ""
        inst_name = item.get("instructor")
        inst_obj = {
            "@type": "Person",
            "name": inst_name
        } if inst_name and inst_name != "TBA" else None

        slots = item.get("slots", [])
        schedule_slots = []
        for s in slots:
            day_code = s.get("day") or s.get("day_code")
            hour = s.get("hour") or s.get("slot_hour")
            room = s.get("room") or s.get("room_name")
            session_type = _resolve_slot_session_type(s, item.get("title") or title)
            slot_entry: dict[str, Any] = {
                "@type": "Schedule",
                "name": _SESSION_LABELS[session_type],
            }
            if day_code and day_code in _DAY_JSONLD_MAP:
                slot_entry["byDay"] = _DAY_JSONLD_MAP[day_code]
            if hour:
                slot_entry["startTime"] = f"{(8 + int(hour)):02d}:00"
                slot_entry["endTime"] = f"{(9 + int(hour)):02d}:00"
            if room and room != "N/A":
                slot_entry["location"] = {"@type": "Room", "name": room}
            schedule_slots.append(slot_entry)

        instance = {
            "@type": "CourseInstance",
            "@id": f"{clean_base}/course/{urllib.parse.quote(course_code, safe='')}?term={urllib.parse.quote(term_id, safe='')}&sec={urllib.parse.quote(sec, safe='')}#instance",
            "name": f"{course_code}.{sec} - {item.get('title') or title}",
            "startDate": f"{start_yr:04d}-{start_mo:02d}-{start_day:02d}",
            "courseMode": "online" if "online" in str(item.get("delivery_method", "")).lower() else "onsite",
        }
        if inst_obj:
            instance["instructor"] = inst_obj
        if schedule_slots:
            instance["courseSchedule"] = schedule_slots
        instances.append(instance)

    return {
        "@context": "https://schema.org",
        "@graph": [
            org,
            {
                "@type": "Course",
                "@id": f"{clean_base}/course/{course_code}#course",
                "courseCode": course_code,
                "name": title,
                "provider": {"@id": org["@id"]},
                **({"numberOfCredits": credits} if credits else {}),
                **({"educationalCredentialAwarded": f"ECTS {ects}"} if ects else {}),
                **({"department": {"@type": "EducationalOrganization", "name": dept_code}} if dept_code else {}),
                "hasCourseInstance": instances
            }
        ]
    }

def instructor_to_json_ld(
    instructor_id: int,
    full_name: str,
    base_url: str = DEFAULT_BASE_URL
) -> dict[str, Any]:
    clean_base = base_url.rstrip("/")
    org = _boun_org_jsonld(clean_base)
    return {
        "@context": "https://schema.org",
        "@graph": [
            org,
            {
                "@type": "Person",
                "@id": f"{clean_base}/instructor/{instructor_id}#person",
                "name": full_name,
                "jobTitle": "Faculty Instructor",
                "worksFor": {"@id": org["@id"]}
            }
        ]
    }

def departments_to_json_ld(
    departments: list[dict[str, Any]],
    base_url: str = DEFAULT_BASE_URL
) -> dict[str, Any]:
    clean_base = base_url.rstrip("/")
    org = _boun_org_jsonld(clean_base)
    return {
        "@context": "https://schema.org",
        "@graph": [
            org,
            {
                "@type": "ItemList",
                "@id": f"{clean_base}/departments#list",
                "name": "Academic Departments at Boğaziçi University",
                "itemListElement": [
                    {
                        "@type": "ListItem",
                        "position": idx + 1,
                        "item": {
                            "@type": "EducationalOrganization",
                            "name": d.get("bolum"),
                            "alternateName": d.get("kisaadi"),
                            "parentOrganization": {"@id": org["@id"]},
                            "url": f"{clean_base}/departments"
                        }
                    }
                    for idx, d in enumerate(departments)
                ]
            }
        ]
    }

VTIMEZONE_ISTANBUL = "\r\n".join([
    "BEGIN:VTIMEZONE",
    "TZID:Europe/Istanbul",
    "BEGIN:STANDARD",
    "TZOFFSETFROM:+0300",
    "TZOFFSETTO:+0300",
    "TZNAME:+03",
    "DTSTART:19700101T000000",
    "END:STANDARD",
    "END:VTIMEZONE"
])

def _escape_ical_text(text: Any) -> str:
    if text is None:
        return ""
    return (
        str(text)
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\r", "\\n")
        .replace("\n", "\\n")
    )


def _sanitize_ical_uid(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9._@-]+", "-", raw).strip("-") or "slot"

# Exact official semester start ("Classes begin") and end ("Classes end" / "Last day of classes")
# sourced from https://academiccalendar.bogazici.edu.tr (akademiktakvim.bogazici.edu.tr)
# mimodept: static OFFICIAL_TERM_BOUNDS table <- exact dates end at 2026-2027-3 -> update annually from academiccalendar.bogazici.edu.tr or scrape into terms table before Fall 2027
OFFICIAL_TERM_BOUNDS: dict[str, tuple[tuple[int, int, int], str]] = {
    "2014-2015-1": ((2014, 9, 22), "20141224T235959Z"),
    "2014-2015-2": ((2015, 2, 9), "20150513T235959Z"),
    "2014-2015-3": ((2015, 6, 18), "20150805T235959Z"),
    "2015-2016-1": ((2015, 9, 28), "20151225T235959Z"),
    "2015-2016-2": ((2016, 2, 8), "20160513T235959Z"),
    "2015-2016-3": ((2016, 6, 16), "20160805T235959Z"),
    "2016-2017-1": ((2016, 9, 19), "20161216T235959Z"),
    "2016-2017-2": ((2017, 2, 6), "20170515T235959Z"),
    "2016-2017-3": ((2017, 6, 15), "20170801T235959Z"),
    "2017-2018-1": ((2017, 9, 18), "20171215T235959Z"),
    "2017-2018-2": ((2018, 2, 5), "20180511T235959Z"),
    "2017-2018-3": ((2018, 6, 25), "20180807T235959Z"),
    "2018-2019-1": ((2018, 9, 20), "20181219T235959Z"),
    "2018-2019-2": ((2019, 2, 7), "20190515T235959Z"),
    "2018-2019-3": ((2019, 6, 24), "20190806T235959Z"),
    "2019-2020-1": ((2019, 9, 19), "20191218T235959Z"),
    "2019-2020-2": ((2020, 2, 6), "20200612T235959Z"),
    "2019-2020-3": ((2020, 8, 4), "20200914T235959Z"),
    "2020-2021-1": ((2020, 10, 22), "20210120T235959Z"),
    "2020-2021-2": ((2021, 3, 18), "20210616T235959Z"),
    "2020-2021-3": ((2021, 7, 16), "20210903T235959Z"),
    "2021-2022-1": ((2021, 10, 6), "20220104T235959Z"),
    "2021-2022-2": ((2022, 2, 23), "20220524T235959Z"),
    "2021-2022-3": ((2022, 6, 24), "20220816T235959Z"),
    "2022-2023-1": ((2022, 9, 28), "20221227T235959Z"),
    "2022-2023-2": ((2023, 2, 20), "20230518T235959Z"),
    "2022-2023-3": ((2023, 6, 20), "20230811T235959Z"),
    "2023-2024-1": ((2023, 9, 27), "20231226T235959Z"),
    "2023-2024-2": ((2024, 2, 12), "20240517T235959Z"),
    "2023-2024-3": ((2024, 6, 25), "20240812T235959Z"),
    "2024-2025-1": ((2024, 9, 23), "20241220T235959Z"),
    "2024-2025-2": ((2025, 2, 10), "20250516T235959Z"),
    "2024-2025-3": ((2025, 6, 24), "20250811T235959Z"),
    "2025-2026-1": ((2025, 9, 22), "20251219T235959Z"),
    "2025-2026-2": ((2026, 2, 9), "20260515T235959Z"),
    "2025-2026-3": ((2026, 6, 24), "20260812T235959Z"),
    "2026-2027-1": ((2026, 9, 21), "20261211T235959Z"),
    "2026-2027-2": ((2027, 1, 18), "20270422T235959Z"),
    "2026-2027-3": ((2027, 6, 30), "20270810T235959Z"),
}

def resolve_term_date_range(term_id: str | None) -> tuple[date, date] | None:
    """Resolve `(start_date, end_date)` for a term ID, or `None` if unparseable."""
    if not term_id:
        return None
    clean = term_id.strip().replace("/", "-")
    if clean in OFFICIAL_TERM_BOUNDS:
        (yr, mo, dy), until_utc = OFFICIAL_TERM_BOUNDS[clean]
        end_date = date(int(until_utc[0:4]), int(until_utc[4:6]), int(until_utc[6:8]))
        return (date(yr, mo, dy), end_date)

    match = _TERM_ID_RE.fullmatch(clean)
    if not match:
        return None
    start_yr = int(match.group(1))
    second_yr = int(match.group(2)) if match.group(2) else None
    sem = int(match.group(3))
    cal_yr = second_yr if (second_yr is not None and sem >= 2) else start_yr

    if sem == 2:
        anchor = date(cal_yr, 2, 9)
        monday = 9 + ((0 - anchor.weekday()) % 7)
        return (date(cal_yr, 2, monday), date(cal_yr, 5, 15))
    if sem == 3:
        anchor = date(cal_yr, 6, 22)
        monday = 22 + ((0 - anchor.weekday()) % 7)
        return (date(cal_yr, 6, monday), date(cal_yr, 8, 12))
    anchor = date(start_yr, 9, 18)
    monday = 18 + ((0 - anchor.weekday()) % 7)
    return (date(start_yr, 9, monday), date(start_yr, 12, 20))


def resolve_current_term_id(
    term_ids: Sequence[str],
    today: date | None = None,
) -> str | None:
    """Pick the active term in Europe/Istanbul; during breaks, prefer the next upcoming term."""
    if not term_ids:
        return None
    ref_date = today or datetime.now(ISTANBUL_TZ).date()
    dated = [
        (tid, bounds[0], bounds[1])
        for tid in term_ids
        if (bounds := resolve_term_date_range(tid)) is not None
    ]
    if not dated:
        return term_ids[0]

    in_session = [entry for entry in dated if entry[1] <= ref_date <= entry[2]]
    if in_session:
        return max(in_session, key=lambda item: item[1])[0]

    upcoming = [entry for entry in dated if entry[1] > ref_date]
    if upcoming:
        return min(upcoming, key=lambda item: item[1])[0]

    return max(dated, key=lambda item: item[2])[0]


def _resolve_semester_bounds(term_id: str | None) -> tuple[tuple[int, int, int], str]:
    # Returns ((start_year, start_month, start_day), until_utc)
    bounds = resolve_term_date_range(term_id)
    if bounds is not None:
        start_d, end_d = bounds
        return ((start_d.year, start_d.month, start_d.day), f"{end_d:%Y%m%d}T235959Z")
    return OFFICIAL_TERM_BOUNDS["2026-2027-1"]

def _canonical_term_key(term_id: str | None) -> str:
    return term_id.strip().replace("/", "-") if term_id else ""


def _term_sort_key(term_id: str) -> tuple[date, str]:
    bounds = resolve_term_date_range(term_id)
    return (bounds[0] if bounds is not None else date.min, _canonical_term_key(term_id))


def _has_valid_ical_slot(item: dict[str, Any]) -> bool:
    for s in item.get("slots") or []:
        day_code = s.get("day") or s.get("day_code")
        slot_hour = s.get("hour") if s.get("hour") is not None else s.get("slot_hour")
        if not day_code or slot_hour is None or day_code not in DAY_ICAL_MAP:
            continue
        try:
            hr = int(slot_hour)
        except (TypeError, ValueError):
            continue
        if 1 <= hr <= 14:
            return True
    return False


def _pick_slotted_ics_term(
    slotted_terms: list[tuple[str, str | None, list[dict[str, Any]]]],
    effective_current: str | None,
    current_canon: str,
) -> tuple[str | None, list[dict[str, Any]]]:
    for canon, raw_tid, items in slotted_terms:
        if current_canon and canon == current_canon:
            return raw_tid, items
    if effective_current:
        cur_key = _term_sort_key(effective_current)
        at_or_before = [e for e in slotted_terms if e[1] and _term_sort_key(e[1]) <= cur_key]
        if at_or_before:
            _, raw_tid, items = max(at_or_before, key=lambda e: _term_sort_key(e[1]))
            return raw_tid, items
    _, raw_tid, items = max(
        slotted_terms,
        key=lambda e: _term_sort_key(e[1]) if e[1] else (date.min, ""),
    )
    return raw_tid, items


def _select_ics_term(
    history_or_course: list[dict[str, Any]],
    target_term: str | None = None,
    current_term_id: str | None = None,
) -> tuple[str | None, list[dict[str, Any]]]:
    """Select the best term and matching entries for iCalendar export without emitting empty calendars when slots exist."""
    if not history_or_course:
        return None, []

    by_canon: dict[str, tuple[str | None, list[dict[str, Any]]]] = {}
    for item in history_or_course:
        raw_tid = item.get("term_id") or item.get("term")
        canon = _canonical_term_key(raw_tid)
        by_canon.setdefault(canon, (raw_tid, []))[1].append(item)

    if target_term:
        return by_canon.get(_canonical_term_key(target_term), (target_term, []))

    distinct_terms = [raw_tid for raw_tid, _ in by_canon.values() if raw_tid]
    effective_current = current_term_id or resolve_current_term_id(distinct_terms)
    current_canon = _canonical_term_key(effective_current)

    slotted_terms = [
        (canon, raw_tid, items)
        for canon, (raw_tid, items) in by_canon.items()
        if any(_has_valid_ical_slot(it) for it in items)
    ]
    if slotted_terms:
        return _pick_slotted_ics_term(slotted_terms, effective_current, current_canon)

    if current_canon and current_canon in by_canon:
        return by_canon[current_canon]
    first_tid = history_or_course[0].get("term_id") or history_or_course[0].get("term")
    first_canon = _canonical_term_key(first_tid)
    return by_canon.get(first_canon, (first_tid, history_or_course))


def generate_course_schedule_ics(
    course_code: str,
    history_or_course: list[dict[str, Any]],
    calendar_title: str | None = None,
    target_term: str | None = None,
    current_term_id: str | None = None,
) -> str:
    from datetime import date, timedelta
    cal_title = _escape_ical_text(calendar_title or f"BOUN {course_code} Schedule")
    now_str = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")

    events = []
    latest_term, target_items = _select_ics_term(
        history_or_course,
        target_term=target_term,
        current_term_id=current_term_id,
    )

    (start_yr, start_mo, start_day), until_utc = _resolve_semester_bounds(latest_term)
    sem_start_date = date(start_yr, start_mo, start_day)

    for item in target_items:
        sec = f".{item.get('section')}" if item.get("section") else ""
        title = item.get("title") or course_code
        instructor = item.get("instructor") or "N/A"
        slots = item.get("slots", [])

        for idx, s in enumerate(slots):
            day_code = s.get("day") or s.get("day_code")
            slot_hour = s.get("hour") or s.get("slot_hour")
            if not day_code or not slot_hour:
                continue

            by_day = DAY_ICAL_MAP.get(day_code)
            day_offset = DAY_OFFSET_MAP.get(day_code, 0)
            if not by_day:
                continue

            try:
                slot_hour_int = int(slot_hour)
            except (TypeError, ValueError):
                continue
            if slot_hour_int < 1 or slot_hour_int > 14:
                continue

            days_ahead = (day_offset - sem_start_date.weekday()) % 7
            first_occurrence = sem_start_date + timedelta(days=days_ahead)
            start_hour = 8 + slot_hour_int
            end_hour = 9 + slot_hour_int

            dt_start = f"{first_occurrence.strftime('%Y%m%d')}T{start_hour:02d}0000"
            dt_end = f"{first_occurrence.strftime('%Y%m%d')}T{end_hour:02d}0000"
            session_type = _resolve_slot_session_type(s, title)
            session_label = _SESSION_LABELS[session_type]
            term_token = str(item.get("term_id") or item.get("term") or latest_term or "term").replace("/", "-")
            uid = _sanitize_ical_uid(
                f"{course_code}{sec}-{term_token}-{session_type}-{day_code}-{slot_hour_int}-{idx}@bountools.com"
            )
            location = s.get("room") or s.get("room_name") or "TBA"

            summary_tag = f" [{session_label}]" if session_type != "class" else ""
            summary_escaped = _escape_ical_text(f"{course_code}{sec}{summary_tag} - {title}")
            location_escaped = _escape_ical_text(location)
            desc_escaped = (
                f"Course: {_escape_ical_text(course_code + sec)}\\n"
                f"Session: {_escape_ical_text(session_label)}\\n"
                f"Title: {_escape_ical_text(title)}\\n"
                f"Instructor: {_escape_ical_text(instructor)}\\n"
                f"Room: {location_escaped}"
            )

            event_lines = [
                "BEGIN:VEVENT",
                f"UID:{uid}",
                f"DTSTAMP:{now_str}",
                f"DTSTART;TZID=Europe/Istanbul:{dt_start}",
                f"DTEND;TZID=Europe/Istanbul:{dt_end}",
                f"RRULE:FREQ=WEEKLY;BYDAY={by_day};UNTIL={until_utc}",
                f"SUMMARY:{summary_escaped}",
                f"LOCATION:{location_escaped}",
                f"DESCRIPTION:{desc_escaped}",
                "STATUS:CONFIRMED",
                "END:VEVENT"
            ]
            events.append("\r\n".join(event_lines))

    return "\r\n".join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//BOUN Archive//Course Catalog 1.0//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{cal_title}",
        "X-WR-TIMEZONE:Europe/Istanbul",
        VTIMEZONE_ISTANBUL,
        *events,
        "END:VCALENDAR"
    ]) + "\r\n"

TURTLE_PREFIXES = """@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix schema: <https://schema.org/> .
@prefix aiiso: <http://purl.org/vocab/aiiso/schema#> .
@prefix void: <http://rdfs.org/ns/void#> .
@prefix dcat: <http://www.w3.org/ns/dcat#> .
@prefix dcterms: <http://purl.org/dc/terms/> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix boun: <https://bountools.com/id/> .
@prefix wd: <https://www.wikidata.org/wiki/> .
"""

DAY_TURTLE_MAP = {
    "M": "schema:Monday",
    "T": "schema:Tuesday",
    "W": "schema:Wednesday",
    "Th": "schema:Thursday",
    "F": "schema:Friday",
    "St": "schema:Saturday",
    "Su": "schema:Sunday",
}

def escape_turtle(val: Any) -> str:
    if val is None:
        return ""
    s = str(val)
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ")

def _sanitize_iri_base(base_url: str) -> str:
    raw = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return DEFAULT_BASE_URL
    if any(ch in raw for ch in ("<", ">", '"', "{", "}", "|", "^", "`", "\\", " ", "\r", "\n")):
        return DEFAULT_BASE_URL
    return raw


def _turtle_iri(base_url: str, *segments: str) -> str:
    clean_base = _sanitize_iri_base(base_url)
    encoded = "/".join(urllib.parse.quote(str(seg), safe="") for seg in segments)
    return f"<{clean_base}/{encoded}>"


def _course_instance_to_turtle(
    course_code: str, clean_code: str, title: str, item: dict[str, Any], base_url: str = DEFAULT_BASE_URL
) -> str:
    t_id = str(item.get("term_id") or "").replace("/", "-")
    sec = str(item.get("section") or "01")
    inst_name = item.get("instructor")
    mode = "online" if "online" in str(item.get("delivery_method", "")).lower() else "onsite"
    inst_props = [
        "a schema:CourseInstance",
        f'schema:name "{escape_turtle(course_code)}.{escape_turtle(sec)} - {escape_turtle(item.get("title") or title)}"',
        f'schema:courseMode "{mode}"',
    ]
    if inst_name and inst_name != "TBA":
        inst_props.append(f'schema:instructor [ a schema:Person ; schema:name "{escape_turtle(inst_name)}" ]')

    for s in item.get("slots", []):
        d_code = s.get("day") or s.get("day_code")
        h = s.get("hour") or s.get("slot_hour")
        r = s.get("room") or s.get("room_name")
        session_type = _resolve_slot_session_type(s, item.get("title") or title)
        sched_props = ["a schema:Schedule", f'schema:name "{_SESSION_LABELS[session_type]}"']
        if d_code and d_code in DAY_TURTLE_MAP:
            sched_props.append(f"schema:byDay {DAY_TURTLE_MAP[d_code]}")
        if h:
            sched_props.append(f'schema:startTime "{(8 + int(h)):02d}:00"')
            sched_props.append(f'schema:endTime "{(9 + int(h)):02d}:00"')
        if r and r != "N/A":
            sched_props.append(f'schema:location [ a schema:Room ; schema:name "{escape_turtle(r)}" ]')
        inst_props.append("schema:courseSchedule [ " + " ; ".join(sched_props) + " ]")

    subj_iri = _turtle_iri(base_url, "id", "course", clean_code, t_id, sec)
    return f"{subj_iri} " + " ;\n    ".join(inst_props) + " .\n"


def course_history_to_turtle(
    course_code: str,
    history: list[dict[str, Any]],
    base_url: str = DEFAULT_BASE_URL,
) -> str:
    clean_base = _sanitize_iri_base(base_url)
    latest = history[0] if history else {}
    title = latest.get("title") or course_code
    dept_code = course_code.split()[0] if " " in course_code else ""
    credits = latest.get("credits")
    ects = latest.get("ects")

    clean_code = course_code.replace(" ", "")
    lines = [
        TURTLE_PREFIXES,
        'boun:university a schema:CollegeOrUniversity, aiiso:Institution ;\n'
        '    schema:name "Boğaziçi University" ;\n'
        '    schema:alternateName "Bogazici Universitesi" ;\n'
        '    schema:url <https://bogazici.edu.tr> ;\n'
        '    schema:sameAs wd:Q853512 .\n',
    ]

    course_props = [
        "a schema:Course",
        f'schema:courseCode "{escape_turtle(course_code)}"',
        f'schema:name "{escape_turtle(title)}"',
        "schema:provider boun:university",
    ]
    if credits is not None:
        course_props.append(f"schema:numberOfCredits {credits}")
    if ects is not None:
        course_props.append(f'schema:educationalCredentialAwarded "ECTS {ects}"')
    if dept_code:
        course_props.append(f"schema:department {_turtle_iri(clean_base, 'id', 'department', dept_code)}")

    for item in history:
        t_id = str(item.get("term_id") or "").replace("/", "-")
        sec = str(item.get("section") or "01")
        inst_iri = _turtle_iri(clean_base, "id", "course", clean_code, t_id, sec)
        course_props.append(f"schema:hasCourseInstance {inst_iri}")

    lines.append(f"{_turtle_iri(clean_base, 'id', 'course', clean_code)} " + " ;\n    ".join(course_props) + " .\n")
    for item in history:
        lines.append(_course_instance_to_turtle(course_code, clean_code, title, item, base_url=clean_base))

    return "\n".join(lines)

def instructor_to_turtle(
    instructor_id: int,
    full_name: str,
    base_url: str = DEFAULT_BASE_URL
) -> str:
    clean_base = _sanitize_iri_base(base_url)
    lines = [
        TURTLE_PREFIXES,
        'boun:university a schema:CollegeOrUniversity, aiiso:Institution ;\n'
        '    schema:name "Boğaziçi University" ;\n'
        '    schema:url <https://bogazici.edu.tr> ;\n'
        '    schema:sameAs wd:Q853512 .\n',
        f"{_turtle_iri(clean_base, 'id', 'instructor', str(instructor_id))} a schema:Person ;\n"
        f'    schema:name "{escape_turtle(full_name)}" ;\n'
        f'    schema:jobTitle "Faculty Instructor" ;\n'
        f'    schema:worksFor boun:university .\n'
    ]
    return '\n'.join(lines)

def departments_to_turtle(
    departments: list[dict[str, Any]],
    base_url: str = DEFAULT_BASE_URL
) -> str:
    clean_base = _sanitize_iri_base(base_url)
    lines = [
        TURTLE_PREFIXES,
        'boun:university a schema:CollegeOrUniversity, aiiso:Institution ;\n'
        '    schema:name "Boğaziçi University" ;\n'
        '    schema:url <https://bogazici.edu.tr> ;\n'
        '    schema:sameAs wd:Q853512 .\n'
    ]
    for d in departments:
        code = d.get("kisaadi", "").strip().upper()
        name = d.get("bolum", "").strip()
        if not code:
            continue
        lines.append(
            f"{_turtle_iri(clean_base, 'id', 'department', code)} a aiiso:Department, schema:EducationalOrganization ;\n"
            f'    schema:alternateName "{escape_turtle(code)}" ;\n'
            f'    schema:name "{escape_turtle(name)}" ;\n'
            f'    schema:parentOrganization boun:university .\n'
        )
    return '\n'.join(lines)

def generate_void_description(base_url: str = DEFAULT_BASE_URL) -> str:
    clean_base = _sanitize_iri_base(base_url)
    return (
        f"{TURTLE_PREFIXES}\n"
        f"boun:university a schema:CollegeOrUniversity, aiiso:Institution ;\n"
        f'    schema:name "Boğaziçi University" ;\n'
        f"    schema:url <https://bogazici.edu.tr> ;\n"
        f"    schema:sameAs wd:Q853512 .\n\n"
        f"<{clean_base}/#dataset> a void:Dataset, dcat:Dataset ;\n"
        f'    dcterms:title "BOUN Archive Academic Knowledge Graph" ;\n'
        f'    dcterms:description "50+ years of historical course schedules, faculties, rooms, and academic offerings at Boğaziçi University." ;\n'
        f"    dcterms:publisher boun:university ;\n"
        f'    dcterms:license <https://creativecommons.org/publicdomain/zero/1.0/> ;\n'
        f"    void:vocabulary <https://schema.org/>, <http://purl.org/vocab/aiiso/schema#> ;\n"
        f"    dcat:distribution [\n"
        f"        a dcat:Distribution ;\n"
        f"        dcat:mediaType \"text/turtle\" ;\n"
        f"        dcat:accessURL <{clean_base}/api/v1/departments>\n"
        f"    ] .\n"
    )

def generate_dcat_catalog_jsonld(base_url: str = DEFAULT_BASE_URL) -> dict[str, Any]:
    clean_base = _sanitize_iri_base(base_url)
    return {
        "@context": {
            "dcat": "http://www.w3.org/ns/dcat#",
            "dcterms": "http://purl.org/dc/terms/",
            "schema": "https://schema.org/",
            "void": "http://rdfs.org/ns/void#"
        },
        "@id": f"{clean_base}/#catalog",
        "@type": "dcat:Catalog",
        "dcterms:title": "BOUN Archive Open Data Catalog",
        "dcterms:description": "Open Academic Course Timetables and Historical Registrar Catalog for Boğaziçi University",
        "dcterms:publisher": {
            "@type": "schema:CollegeOrUniversity",
            "schema:name": "Boğaziçi University",
            "schema:url": "https://bogazici.edu.tr"
        },
        "dcat:dataset": [
            {
                "@id": f"{clean_base}/#dataset",
                "@type": "dcat:Dataset",
                "dcterms:title": "BOUN Archive Course Schedules & Analytics",
                "dcterms:description": "Comprehensive historical dataset of course offerings, time slots, instructors, and quota history.",
                "dcat:distribution": [
                    {
                        "@type": "dcat:Distribution",
                        "dcat:mediaType": "application/ld+json",
                        "dcat:accessURL": f"{clean_base}/api/v1/departments"
                    },
                    {
                        "@type": "dcat:Distribution",
                        "dcat:mediaType": "text/turtle",
                        "dcat:accessURL": f"{clean_base}/api/v1/departments"
                    }
                ]
            }
        ]
    }

