import heapq
import time
from collections.abc import Iterator
from itertools import combinations
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session, defer, joinedload

from . import models, schemas
from .sync import normalize_code_compact

DAY_ORDER = ["M", "T", "W", "Th", "F", "St", "Su"]
_VALID_DAY_SET = frozenset(DAY_ORDER)


class SectionSlotData:
    def __init__(
        self,
        course_id: int,
        course_code: str,
        section: str,
        title: str,
        instructor: str,
        credits: float | None,
        ects: float | None,
        slots: list[dict[str, Any]],
    ):
        self.course_id = course_id
        self.course_code = course_code
        self.section = section
        self.title = title
        self.instructor = instructor
        self.credits = float(credits) if credits is not None else 0.0
        self.ects = float(ects) if ects is not None else 0.0
        self.slots = slots
        self.occupied_slots: set[tuple[str, int]] = {
            (str(s["day_code"]).strip(), int(s["slot_hour"]))
            for s in slots
            if s.get("day_code")
            and str(s["day_code"]).strip().upper() not in ("TBA", "N/A")
            and s.get("slot_hour") is not None
        }

    def has_conflict(self, other: "SectionSlotData") -> bool:
        return bool(self.occupied_slots.intersection(other.occupied_slots))


def calculate_schedule_metrics(selected_sections: list[SectionSlotData]) -> dict[str, Any]:
    day_hours: dict[str, list[int]] = {}
    for sec in selected_sections:
        for s in sec.slots:
            d = str(s.get("day_code") or "").strip()
            h = s.get("slot_hour")
            if d in _VALID_DAY_SET and h is not None:
                day_hours.setdefault(d, []).append(int(h))

    campus_days = [d for d in DAY_ORDER if d in day_hours]
    total_gaps = 0
    for hours in day_hours.values():
        if len(hours) > 1:
            sorted_h = sorted(set(hours))
            span = sorted_h[-1] - sorted_h[0] + 1
            gaps = span - len(sorted_h)
            total_gaps += max(0, gaps)

    raw_score = 100.0 - (total_gaps * 5.0) - (len(campus_days) * 8.0)
    tba_count = sum(1 for sec in selected_sections if sec.instructor in ("TBA", "STAFF", "N/A"))
    raw_score -= tba_count * 4.0

    return {
        "raw_score": raw_score,
        "score": round(max(0.0, raw_score), 2),
        "campus_days": campus_days,
        "total_gap_hours": total_gaps,
        "total_credits": round(sum(sec.credits for sec in selected_sections), 2),
        "total_ects": round(sum(sec.ects for sec in selected_sections), 2),
    }


def fetch_course_sections(
    db: Session,
    term_id: str,
    course_codes: list[str],
) -> dict[str, list[SectionSlotData]]:
    results: dict[str, list[SectionSlotData]] = {}

    compact_to_requested: dict[str, list[str]] = {}
    for raw_code in course_codes:
        req_key = " ".join((raw_code or "").strip().split()).upper()
        compact_key = normalize_code_compact(req_key)
        if req_key and compact_key:
            compact_to_requested.setdefault(compact_key, [])
            if req_key not in compact_to_requested[compact_key]:
                compact_to_requested[compact_key].append(req_key)

    if not compact_to_requested:
        return results

    courses = (
        db.query(models.Course)
        .options(
            defer(models.Course.syllabus_text),
            joinedload(models.Course.instructor),
            joinedload(models.Course.slots).joinedload(models.CourseSlot.room),
        )
        .filter(
            models.Course.term_id == term_id,
            func.upper(func.replace(models.Course.course_code, " ", "")).in_(list(compact_to_requested.keys())),
        )
        .order_by(models.Course.course_code, models.Course.section)
        .all()
    )

    for c in courses:
        compact_key = normalize_code_compact(c.course_code)
        if not compact_key:
            continue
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
                "room_name": s.room.name if s.room else "N/A",
            }
            for idx, s in enumerate(ordered_slots)
        ]

        sec_data = SectionSlotData(
            course_id=c.id,
            course_code=c.course_code,
            section=c.section or "01",
            title=c.title or c.course_code,
            instructor=c.instructor.full_name if c.instructor else "TBA",
            credits=c.credits,
            ects=c.ects,
            slots=slots_data,
        )
        for req_key in compact_to_requested.get(compact_key, []):
            results.setdefault(req_key, []).append(sec_data)

    return results


_MAX_TIMEOUT_SECONDS = 2.5
_MAX_EXPLORED_STATES = 15000


def _filter_sections_by_constraints(
    sections_by_course: dict[str, list[SectionSlotData]],
    request: schemas.ScheduleOptimizationRequest,
) -> dict[str, list[SectionSlotData]]:
    avoid_days_set = set(request.avoid_days)
    filtered_by_course: dict[str, list[SectionSlotData]] = {}
    for code, sec_list in sections_by_course.items():
        valid_secs = []
        for sec in sec_list:
            hours = [h for _, h in sec.occupied_slots]
            if hours and (min(hours) < request.min_hour or max(hours) > request.max_hour):
                continue
            if avoid_days_set and any(d in avoid_days_set for d, _ in sec.occupied_slots):
                continue
            valid_secs.append(sec)
        filtered_by_course[code] = valid_secs
    return filtered_by_course


def _iter_candidate_groups(
    required_keys: list[str], elective_keys: list[str], num_electives: int
) -> Iterator[list[str]]:
    if num_electives <= 0:
        yield list(required_keys)
        return
    for elect_comb in combinations(elective_keys, num_electives):
        yield required_keys + list(elect_comb)


def _budget_exhausted(states_count: int, start_time: float) -> bool:
    return (
        states_count >= _MAX_EXPLORED_STATES
        or time.monotonic() - start_time > _MAX_TIMEOUT_SECONDS
    )


def _record_valid_combination(
    current_assignment: list[SectionSlotData],
    max_campus_days: int | None,
    top_heap: list[tuple[float, int, int, int, dict[str, Any]]],
    max_results: int,
    total_found: list[int],
) -> None:
    metrics = calculate_schedule_metrics(current_assignment)
    if max_campus_days and len(metrics["campus_days"]) > max_campus_days:
        return
    total_found[0] += 1
    entry = (
        float(metrics["raw_score"]),
        -int(metrics["total_gap_hours"]),
        -len(metrics["campus_days"]),
        -total_found[0],
        {"sections": list(current_assignment), "metrics": metrics},
    )
    if len(top_heap) < max_results:
        heapq.heappush(top_heap, entry)
    elif entry > top_heap[0]:
        heapq.heapreplace(top_heap, entry)


def _search_course_group(
    course_list: list[str],
    index: int,
    current_assignment: list[SectionSlotData],
    current_occupied: set[tuple[str, int]],
    current_days: set[str],
    filtered_by_course: dict[str, list[SectionSlotData]],
    max_campus_days: int | None,
    top_heap: list[tuple[float, int, int, int, dict[str, Any]]],
    max_results: int,
    total_found: list[int],
    states_count: list[int],
    start_time: float,
) -> None:
    if _budget_exhausted(states_count[0], start_time):
        return
    states_count[0] += 1
    if index == len(course_list):
        _record_valid_combination(current_assignment, max_campus_days, top_heap, max_results, total_found)
        return

    for sec in filtered_by_course.get(course_list[index], []):
        if _budget_exhausted(states_count[0], start_time):
            break
        if sec.occupied_slots.intersection(current_occupied):
            continue
        next_days = current_days.union(d for d, _ in sec.occupied_slots)
        if max_campus_days and len(next_days) > max_campus_days:
            continue
        _search_course_group(
            course_list,
            index + 1,
            current_assignment + [sec],
            current_occupied.union(sec.occupied_slots),
            next_days,
            filtered_by_course,
            max_campus_days,
            top_heap,
            max_results,
            total_found,
            states_count,
            start_time,
        )


def _run_csp_backtrack(
    candidate_group_sets: Iterator[list[str]] | list[list[str]],
    filtered_by_course: dict[str, list[SectionSlotData]],
    max_campus_days: int | None,
    max_results: int,
) -> tuple[list[dict[str, Any]], int]:
    start_time = time.monotonic()
    top_heap: list[tuple[float, int, int, int, dict[str, Any]]] = []
    total_found = [0]
    states_count = [0]

    for group_set in candidate_group_sets:
        if _budget_exhausted(states_count[0], start_time):
            break
        # MRV ordering: explore courses with fewest valid sections first
        mrv_group = sorted(group_set, key=lambda code: len(filtered_by_course.get(code, [])))
        _search_course_group(
            mrv_group,
            0,
            [],
            set(),
            set(),
            filtered_by_course,
            max_campus_days,
            top_heap,
            max_results,
            total_found,
            states_count,
            start_time,
        )

    ordered = sorted(top_heap, key=lambda item: (item[0], item[1], item[2], item[3]), reverse=True)
    return [item[4] for item in ordered], total_found[0]


def _serialize_combinations(top_results: list[dict[str, Any]]) -> list[schemas.TimetableCombination]:
    result_combinations: list[schemas.TimetableCombination] = []
    for item in top_results:
        metrics = item["metrics"]
        sections_out = [
            schemas.TimetableSection(
                id=s.course_id,
                course_code=s.course_code,
                section=s.section,
                title=s.title,
                instructor=s.instructor,
                credits=s.credits,
                ects=s.ects,
                slots=s.slots,
            )
            for s in item["sections"]
        ]
        result_combinations.append(
            schemas.TimetableCombination(
                score=metrics["score"],
                total_credits=metrics["total_credits"],
                total_ects=metrics["total_ects"],
                campus_days=metrics["campus_days"],
                total_gap_hours=metrics["total_gap_hours"],
                sections=sections_out,
            )
        )
    return result_combinations


def _normalize_course_list(raw_codes: list[str]) -> list[str]:
    seen_compact: set[str] = set()
    normalized: list[str] = []
    for raw in raw_codes:
        norm = " ".join((raw or "").split()).upper()
        compact = normalize_code_compact(norm)
        if norm and compact and compact not in seen_compact:
            seen_compact.add(compact)
            normalized.append(norm)
    return normalized


def prepare_requested_course_codes(request: schemas.ScheduleOptimizationRequest) -> tuple[list[str], list[str]]:
    required_course_keys = _normalize_course_list(request.target_courses)
    required_compact = {normalize_code_compact(c) for c in required_course_keys}
    elective_pool = [
        c
        for c in _normalize_course_list(request.candidate_electives)
        if normalize_code_compact(c) not in required_compact
    ]
    return required_course_keys, elective_pool


def _empty_opt_response(term_id: str, message: str) -> schemas.ScheduleOptimizationResponse:
    return schemas.ScheduleOptimizationResponse(
        term_id=term_id,
        success=False,
        total_combinations_found=0,
        combinations=[],
        message=message,
    )


def solve_schedule_from_sections(
    sections_by_course: dict[str, list[SectionSlotData]],
    request: schemas.ScheduleOptimizationRequest,
) -> schemas.ScheduleOptimizationResponse:
    required_course_keys, elective_pool = prepare_requested_course_codes(request)

    if not required_course_keys and request.num_electives_needed == 0:
        return _empty_opt_response(request.term_id, "At least one required course or elective must be specified.")

    missing_required = [c for c in required_course_keys if not sections_by_course.get(c)]
    if missing_required:
        return _empty_opt_response(
            request.term_id, f"Courses not offered in term {request.term_id}: {', '.join(missing_required)}"
        )

    filtered_by_course = _filter_sections_by_constraints(sections_by_course, request)
    pruned_required = [c for c in required_course_keys if not filtered_by_course.get(c)]
    if pruned_required:
        return _empty_opt_response(
            request.term_id,
            f"No sections available for {', '.join(pruned_required)} matching your hour and day constraints.",
        )

    elective_course_keys = [e for e in elective_pool if filtered_by_course.get(e)]
    if request.num_electives_needed > len(elective_course_keys):
        return _empty_opt_response(
            request.term_id,
            f"Requested {request.num_electives_needed} elective(s), but only {len(elective_course_keys)} candidate(s) match constraints.",
        )

    candidate_group_sets = _iter_candidate_groups(
        required_course_keys, elective_course_keys, request.num_electives_needed
    )
    top_combinations, total_found = _run_csp_backtrack(
        candidate_group_sets,
        filtered_by_course,
        request.max_campus_days,
        request.max_results,
    )
    result_combinations = _serialize_combinations(top_combinations)
    return schemas.ScheduleOptimizationResponse(
        term_id=request.term_id,
        success=len(result_combinations) > 0,
        total_combinations_found=total_found,
        combinations=result_combinations,
        message=(
            f"Found {total_found} conflict-free schedule combinations."
            if total_found
            else "No conflict-free schedule combination could be resolved for the chosen constraints."
        ),
    )


def solve_schedule_csp(
    db: Session,
    request: schemas.ScheduleOptimizationRequest,
) -> schemas.ScheduleOptimizationResponse:
    required_course_keys, elective_pool = prepare_requested_course_codes(request)
    if not required_course_keys and request.num_electives_needed == 0:
        return _empty_opt_response(request.term_id, "At least one required course or elective must be specified.")
    sections_by_course = fetch_course_sections(db, request.term_id, required_course_keys + elective_pool)
    return solve_schedule_from_sections(sections_by_course, request)
