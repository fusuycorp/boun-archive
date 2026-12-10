"""ects numeric and 4-tuple course key with widened columns

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-10 10:30:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _dedup_courses(bind, *, include_dept: bool) -> None:
    partition = "term_id, dept_kisaadi, course_code, section" if include_dept else "term_id, course_code, section"
    dup_rows = bind.execute(
        text(
            f"""
            WITH ranked AS (
                SELECT id,
                       FIRST_VALUE(id) OVER (PARTITION BY {partition} ORDER BY id ASC) AS keep_id,
                       ROW_NUMBER() OVER (PARTITION BY {partition} ORDER BY id ASC) AS rn
                FROM courses
            )
            SELECT id, keep_id FROM ranked WHERE rn > 1
            """
        )
    ).fetchall()
    for dup_id, keep_id in dup_rows:
        has_slots = bind.execute(
            text("SELECT 1 FROM course_slots WHERE course_id = :keep_id LIMIT 1"),
            {"keep_id": keep_id},
        ).first()
        if has_slots is None:
            bind.execute(
                text("UPDATE course_slots SET course_id = :keep_id WHERE course_id = :dup_id"),
                {"keep_id": keep_id, "dup_id": dup_id},
            )
        else:
            bind.execute(text("DELETE FROM course_slots WHERE course_id = :dup_id"), {"dup_id": dup_id})
        bind.execute(text("DELETE FROM courses WHERE id = :dup_id"), {"dup_id": dup_id})


def _dedup_quota_snapshots(bind) -> None:
    bind.execute(
        text(
            """
            WITH ranked AS (
                SELECT id,
                       ROW_NUMBER() OVER (
                           PARTITION BY term_id, course_code, section, department, captured_at
                           ORDER BY id ASC
                       ) AS rn
                FROM quota_snapshots
            )
            DELETE FROM quota_snapshots WHERE id IN (SELECT id FROM ranked WHERE rn > 1)
            """
        )
    )


def _upgrade_postgres() -> None:
    op.execute("ALTER TABLE courses DROP CONSTRAINT IF EXISTS uq_courses_term_code_section")
    op.execute("ALTER TABLE courses DROP CONSTRAINT IF EXISTS uq_courses_term_dept_code_section")

    op.execute("ALTER TABLE terms ALTER COLUMN id TYPE VARCHAR(20)")
    op.execute("ALTER TABLE departments ALTER COLUMN kisaadi TYPE VARCHAR(16)")
    op.execute("ALTER TABLE instructors ALTER COLUMN full_name TYPE VARCHAR(255)")
    op.execute("ALTER TABLE rooms ALTER COLUMN name TYPE VARCHAR(100)")

    op.execute("ALTER TABLE courses ALTER COLUMN term_id TYPE VARCHAR(20)")
    op.execute("ALTER TABLE courses ALTER COLUMN dept_kisaadi TYPE VARCHAR(16)")
    op.execute("ALTER TABLE courses ALTER COLUMN course_code TYPE VARCHAR(32)")
    op.execute("ALTER TABLE courses ALTER COLUMN section TYPE VARCHAR(10)")
    op.execute("ALTER TABLE courses ALTER COLUMN credits TYPE NUMERIC(4, 1) USING credits::NUMERIC(4, 1)")
    op.execute("ALTER TABLE courses ALTER COLUMN ects TYPE NUMERIC(4, 1) USING ects::NUMERIC(4, 1)")
    op.execute("ALTER TABLE courses ALTER COLUMN delivery_method TYPE VARCHAR(100)")

    op.execute("ALTER TABLE quota_snapshots ALTER COLUMN term_id TYPE VARCHAR(20)")
    op.execute("ALTER TABLE quota_snapshots ALTER COLUMN course_code TYPE VARCHAR(32)")
    op.execute("ALTER TABLE quota_snapshots ALTER COLUMN section TYPE VARCHAR(10)")
    op.execute("ALTER TABLE quota_snapshots ALTER COLUMN department TYPE VARCHAR(150)")
    op.execute("ALTER TABLE quota_snapshots ALTER COLUMN quota TYPE VARCHAR(32)")
    op.execute("ALTER TABLE quota_snapshots ALTER COLUMN current TYPE VARCHAR(32)")

    op.execute("ALTER TABLE course_changes ALTER COLUMN term_id TYPE VARCHAR(20)")
    op.execute("ALTER TABLE course_changes ALTER COLUMN dept_kisaadi TYPE VARCHAR(16)")
    op.execute("ALTER TABLE course_changes ALTER COLUMN course_code TYPE VARCHAR(32)")
    op.execute("ALTER TABLE course_changes ALTER COLUMN section TYPE VARCHAR(10)")

    op.execute("ALTER TABLE course_catalog ALTER COLUMN course_code TYPE VARCHAR(32)")
    op.execute("ALTER TABLE sync_state ALTER COLUMN last_cursor TYPE TEXT")

    op.execute(
        "ALTER TABLE courses ADD CONSTRAINT uq_courses_term_dept_code_section "
        "UNIQUE NULLS NOT DISTINCT (term_id, dept_kisaadi, course_code, section)"
    )
    op.execute("ALTER TABLE quota_snapshots DROP CONSTRAINT IF EXISTS uq_quota_snapshot_entry")
    op.execute(
        "ALTER TABLE quota_snapshots ADD CONSTRAINT uq_quota_snapshot_entry "
        "UNIQUE NULLS NOT DISTINCT (term_id, course_code, section, department, captured_at)"
    )


def _upgrade_sqlite(inspector) -> None:
    course_uqs = {uq["name"] for uq in inspector.get_unique_constraints("courses") if uq.get("name")}
    with op.batch_alter_table("terms") as batch_op:
        batch_op.alter_column("id", existing_type=sa.String(15), type_=sa.String(20))
    with op.batch_alter_table("departments") as batch_op:
        batch_op.alter_column("kisaadi", existing_type=sa.String(10), type_=sa.String(16))
    with op.batch_alter_table("instructors") as batch_op:
        batch_op.alter_column("full_name", existing_type=sa.String(100), type_=sa.String(255))
    with op.batch_alter_table("rooms") as batch_op:
        batch_op.alter_column("name", existing_type=sa.String(50), type_=sa.String(100))

    with op.batch_alter_table("courses") as batch_op:
        if "uq_courses_term_code_section" in course_uqs:
            batch_op.drop_constraint("uq_courses_term_code_section", type_="unique")
        batch_op.alter_column("term_id", existing_type=sa.String(15), type_=sa.String(20))
        batch_op.alter_column("dept_kisaadi", existing_type=sa.String(10), type_=sa.String(16))
        batch_op.alter_column("course_code", existing_type=sa.String(20), type_=sa.String(32))
        batch_op.alter_column("section", existing_type=sa.String(5), type_=sa.String(10))
        batch_op.alter_column("credits", existing_type=sa.Integer(), type_=sa.Numeric(4, 1, asdecimal=False))
        batch_op.alter_column("ects", existing_type=sa.Integer(), type_=sa.Numeric(4, 1, asdecimal=False))
        batch_op.alter_column("delivery_method", existing_type=sa.String(50), type_=sa.String(100))
        if "uq_courses_term_dept_code_section" not in course_uqs:
            batch_op.create_unique_constraint(
                "uq_courses_term_dept_code_section",
                ["term_id", "dept_kisaadi", "course_code", "section"],
            )

    with op.batch_alter_table("quota_snapshots") as batch_op:
        batch_op.alter_column("term_id", existing_type=sa.String(15), type_=sa.String(20))
        batch_op.alter_column("course_code", existing_type=sa.String(20), type_=sa.String(32))
        batch_op.alter_column("section", existing_type=sa.String(5), type_=sa.String(10))
        batch_op.alter_column("department", existing_type=sa.String(100), type_=sa.String(150))
        batch_op.alter_column("quota", existing_type=sa.String(20), type_=sa.String(32))
        batch_op.alter_column("current", existing_type=sa.String(20), type_=sa.String(32))

    with op.batch_alter_table("course_changes") as batch_op:
        batch_op.alter_column("term_id", existing_type=sa.String(15), type_=sa.String(20))
        batch_op.alter_column("dept_kisaadi", existing_type=sa.String(10), type_=sa.String(16))
        batch_op.alter_column("course_code", existing_type=sa.String(20), type_=sa.String(32))
        batch_op.alter_column("section", existing_type=sa.String(5), type_=sa.String(10))

    with op.batch_alter_table("course_catalog") as batch_op:
        batch_op.alter_column("course_code", existing_type=sa.String(20), type_=sa.String(32))

    with op.batch_alter_table("sync_state") as batch_op:
        batch_op.alter_column("last_cursor", existing_type=sa.String(100), type_=sa.Text())


def _downgrade_postgres() -> None:
    op.execute("ALTER TABLE courses DROP CONSTRAINT IF EXISTS uq_courses_term_dept_code_section")
    op.execute("ALTER TABLE quota_snapshots DROP CONSTRAINT IF EXISTS uq_quota_snapshot_entry")

    op.execute("ALTER TABLE sync_state ALTER COLUMN last_cursor TYPE VARCHAR(100) USING LEFT(last_cursor, 100)")
    op.execute("ALTER TABLE course_catalog ALTER COLUMN course_code TYPE VARCHAR(20) USING LEFT(course_code, 20)")

    op.execute("ALTER TABLE course_changes ALTER COLUMN section TYPE VARCHAR(5) USING LEFT(section, 5)")
    op.execute("ALTER TABLE course_changes ALTER COLUMN course_code TYPE VARCHAR(20) USING LEFT(course_code, 20)")
    op.execute("ALTER TABLE course_changes ALTER COLUMN dept_kisaadi TYPE VARCHAR(10) USING LEFT(dept_kisaadi, 10)")
    op.execute("ALTER TABLE course_changes ALTER COLUMN term_id TYPE VARCHAR(15) USING LEFT(term_id, 15)")

    op.execute("ALTER TABLE quota_snapshots ALTER COLUMN current TYPE VARCHAR(20) USING LEFT(current, 20)")
    op.execute("ALTER TABLE quota_snapshots ALTER COLUMN quota TYPE VARCHAR(20) USING LEFT(quota, 20)")
    op.execute("ALTER TABLE quota_snapshots ALTER COLUMN department TYPE VARCHAR(100) USING LEFT(department, 100)")
    op.execute("ALTER TABLE quota_snapshots ALTER COLUMN section TYPE VARCHAR(5) USING LEFT(section, 5)")
    op.execute("ALTER TABLE quota_snapshots ALTER COLUMN course_code TYPE VARCHAR(20) USING LEFT(course_code, 20)")
    op.execute("ALTER TABLE quota_snapshots ALTER COLUMN term_id TYPE VARCHAR(15) USING LEFT(term_id, 15)")

    op.execute("ALTER TABLE courses ALTER COLUMN delivery_method TYPE VARCHAR(50) USING LEFT(delivery_method, 50)")
    op.execute("ALTER TABLE courses ALTER COLUMN ects TYPE INTEGER USING ROUND(ects)::INTEGER")
    op.execute("ALTER TABLE courses ALTER COLUMN credits TYPE INTEGER USING ROUND(credits)::INTEGER")
    op.execute("ALTER TABLE courses ALTER COLUMN section TYPE VARCHAR(5) USING LEFT(section, 5)")
    op.execute("ALTER TABLE courses ALTER COLUMN course_code TYPE VARCHAR(20) USING LEFT(course_code, 20)")
    op.execute("ALTER TABLE courses ALTER COLUMN dept_kisaadi TYPE VARCHAR(10) USING LEFT(dept_kisaadi, 10)")
    op.execute("ALTER TABLE courses ALTER COLUMN term_id TYPE VARCHAR(15) USING LEFT(term_id, 15)")

    op.execute("ALTER TABLE rooms ALTER COLUMN name TYPE VARCHAR(50) USING LEFT(name, 50)")
    op.execute("ALTER TABLE instructors ALTER COLUMN full_name TYPE VARCHAR(100) USING LEFT(full_name, 100)")
    op.execute("ALTER TABLE departments ALTER COLUMN kisaadi TYPE VARCHAR(10) USING LEFT(kisaadi, 10)")
    op.execute("ALTER TABLE terms ALTER COLUMN id TYPE VARCHAR(15) USING LEFT(id, 15)")

    op.execute(
        "ALTER TABLE courses ADD CONSTRAINT uq_courses_term_code_section UNIQUE (term_id, course_code, section)"
    )
    op.execute(
        "ALTER TABLE quota_snapshots ADD CONSTRAINT uq_quota_snapshot_entry "
        "UNIQUE (term_id, course_code, section, department, captured_at)"
    )


def _downgrade_sqlite(inspector) -> None:
    course_uqs = {uq["name"] for uq in inspector.get_unique_constraints("courses") if uq.get("name")}
    with op.batch_alter_table("sync_state") as batch_op:
        batch_op.alter_column("last_cursor", existing_type=sa.Text(), type_=sa.String(100))
    with op.batch_alter_table("course_catalog") as batch_op:
        batch_op.alter_column("course_code", existing_type=sa.String(32), type_=sa.String(20))
    with op.batch_alter_table("course_changes") as batch_op:
        batch_op.alter_column("section", existing_type=sa.String(10), type_=sa.String(5))
        batch_op.alter_column("course_code", existing_type=sa.String(32), type_=sa.String(20))
        batch_op.alter_column("dept_kisaadi", existing_type=sa.String(16), type_=sa.String(10))
        batch_op.alter_column("term_id", existing_type=sa.String(20), type_=sa.String(15))
    with op.batch_alter_table("quota_snapshots") as batch_op:
        batch_op.alter_column("current", existing_type=sa.String(32), type_=sa.String(20))
        batch_op.alter_column("quota", existing_type=sa.String(32), type_=sa.String(20))
        batch_op.alter_column("department", existing_type=sa.String(150), type_=sa.String(100))
        batch_op.alter_column("section", existing_type=sa.String(10), type_=sa.String(5))
        batch_op.alter_column("course_code", existing_type=sa.String(32), type_=sa.String(20))
        batch_op.alter_column("term_id", existing_type=sa.String(20), type_=sa.String(15))
    with op.batch_alter_table("courses") as batch_op:
        if "uq_courses_term_dept_code_section" in course_uqs:
            batch_op.drop_constraint("uq_courses_term_dept_code_section", type_="unique")
        batch_op.alter_column("delivery_method", existing_type=sa.String(100), type_=sa.String(50))
        batch_op.alter_column("ects", existing_type=sa.Numeric(4, 1, asdecimal=False), type_=sa.Integer())
        batch_op.alter_column("credits", existing_type=sa.Numeric(4, 1, asdecimal=False), type_=sa.Integer())
        batch_op.alter_column("section", existing_type=sa.String(10), type_=sa.String(5))
        batch_op.alter_column("course_code", existing_type=sa.String(32), type_=sa.String(20))
        batch_op.alter_column("dept_kisaadi", existing_type=sa.String(16), type_=sa.String(10))
        batch_op.alter_column("term_id", existing_type=sa.String(20), type_=sa.String(15))
        if "uq_courses_term_code_section" not in course_uqs:
            batch_op.create_unique_constraint(
                "uq_courses_term_code_section",
                ["term_id", "course_code", "section"],
            )
    with op.batch_alter_table("rooms") as batch_op:
        batch_op.alter_column("name", existing_type=sa.String(100), type_=sa.String(50))
    with op.batch_alter_table("instructors") as batch_op:
        batch_op.alter_column("full_name", existing_type=sa.String(255), type_=sa.String(100))
    with op.batch_alter_table("departments") as batch_op:
        batch_op.alter_column("kisaadi", existing_type=sa.String(16), type_=sa.String(10))
    with op.batch_alter_table("terms") as batch_op:
        batch_op.alter_column("id", existing_type=sa.String(20), type_=sa.String(15))


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    inspector = sa_inspect(bind)

    _dedup_courses(bind, include_dept=True)
    _dedup_quota_snapshots(bind)

    if is_pg:
        _upgrade_postgres()
    else:
        _upgrade_sqlite(inspector)


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    inspector = sa_inspect(bind)

    _dedup_courses(bind, include_dept=False)

    if is_pg:
        _downgrade_postgres()
    else:
        _downgrade_sqlite(inspector)
