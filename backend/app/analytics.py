
from sqlalchemy import func, literal_column
from sqlalchemy.orm import Session

from . import models

VALID_HEATMAP_DAYS = ("M", "T", "W", "Th", "F", "St", "Su")
MIN_SLOT_HOUR = 1
MAX_SLOT_HOUR = 14


class MacroEngine:
    """
    High-performance engine for university-wide historical analytics.
    Uses SQLAlchemy for direct DB aggregations.
    """

    @staticmethod
    def get_department_evolution(db: Session):
        # Count of courses per department per academic year (extracted from term_id prefix)
        year_expr = func.substr(models.Course.term_id, literal_column("1"), literal_column("4"))
        results = (
            db.query(
                models.Course.dept_kisaadi,
                year_expr.label("year"),
                func.count(models.Course.id).label("count"),
            )
            .filter(
                models.Course.term_id.isnot(None),
                models.Course.dept_kisaadi.isnot(None),
                models.Course.dept_kisaadi != "",
            )
            .group_by(models.Course.dept_kisaadi, year_expr)
            .all()
        )

        valid_rows = [
            r for r in results if r.dept_kisaadi and r.year and len(r.year) == 4 and r.year.isdigit()
        ]
        all_years = sorted({r.year for r in valid_rows})

        raw_data: dict[str, dict[str, int]] = {}
        totals: dict[str, int] = {}

        for r in valid_rows:
            if r.dept_kisaadi not in raw_data:
                raw_data[r.dept_kisaadi] = {y: 0 for y in all_years}
                totals[r.dept_kisaadi] = 0
            raw_data[r.dept_kisaadi][r.year] = r.count
            totals[r.dept_kisaadi] += r.count

        # Order departments deterministically by total historical offering volume (descending)
        ordered_departments = {
            dept: raw_data[dept]
            for dept in sorted(raw_data.keys(), key=lambda d: (-totals[d], d))
        }

        return {
            "years": all_years,
            "departments": ordered_departments,
        }

    @staticmethod
    def get_scheduling_heatmap(db: Session, decade: int | None = None):
        query = (
            db.query(
                models.CourseSlot.day_code,
                models.CourseSlot.slot_hour,
                func.count(models.CourseSlot.id).label("count"),
            )
            .join(models.Course)
            .filter(
                models.CourseSlot.day_code.in_(VALID_HEATMAP_DAYS),
                models.CourseSlot.slot_hour.between(MIN_SLOT_HOUR, MAX_SLOT_HOUR),
            )
        )

        if decade is not None:
            start_year = f"{int(decade):04d}"
            end_year_bound = f"{int(decade) + 10:04d}"
            query = query.filter(
                models.Course.term_id.isnot(None),
                func.substr(models.Course.term_id, literal_column("1"), literal_column("4")) >= start_year,
                func.substr(models.Course.term_id, literal_column("1"), literal_column("4")) < end_year_bound,
            )

        results = query.group_by(
            models.CourseSlot.day_code,
            models.CourseSlot.slot_hour,
        ).all()

        return [r._asdict() for r in results]
