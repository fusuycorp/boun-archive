"""add typed session_type, slot_order, and instructor_id to course_slots

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-10 09:50:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect as sa_inspect

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _backfill_course_slots(is_pg: bool) -> None:
    if is_pg:
        op.execute(
            """
            UPDATE course_slots AS cs
            SET session_type = CASE
                WHEN regexp_replace(
                    translate(lower(trim(cs.slot_title)), 'İıŞşĞğÜüÖöÇç', 'iissgguuoocc'),
                    '\\s+', ' ', 'g'
                ) ~ '^(?:p\\.?\\s*s\\.?|problem\\s+session|uygulama)(?:\\s*\\d+)?$' THEN 'ps'
                WHEN regexp_replace(
                    translate(lower(trim(cs.slot_title)), 'İıŞşĞğÜüÖöÇç', 'iissgguuoocc'),
                    '\\s+', ' ', 'g'
                ) ~ '^(?:lab(?:oratory|oratuvar)?\\.?)(?:\\s*\\d+)?$' THEN 'lab'
                ELSE 'class'
            END
            FROM courses AS c
            WHERE cs.course_id = c.id
              AND cs.slot_title IS NOT NULL
              AND trim(cs.slot_title) <> ''
              AND lower(trim(cs.slot_title)) <> lower(trim(COALESCE(c.title, '')))
            """
        )
        op.execute(
            """
            WITH ordered AS (
                SELECT id, ROW_NUMBER() OVER (PARTITION BY course_id ORDER BY id) - 1 AS ord
                FROM course_slots
            )
            UPDATE course_slots AS cs
            SET slot_order = ordered.ord
            FROM ordered
            WHERE cs.id = ordered.id
            """
        )
        return

    op.execute(
        """
        UPDATE course_slots
        SET session_type = CASE
            WHEN upper(trim(slot_title)) IN ('P.S.', 'PS', 'P.S', 'PROBLEM SESSION', 'UYGULAMA') THEN 'ps'
            WHEN upper(trim(slot_title)) IN ('LAB', 'LAB.', 'LAB2', 'LABORATORY', 'LABORATUVAR') THEN 'lab'
            ELSE 'class'
        END
        WHERE slot_title IS NOT NULL
          AND trim(slot_title) <> ''
          AND lower(trim(slot_title)) <> COALESCE(
              (SELECT lower(trim(title)) FROM courses WHERE courses.id = course_slots.course_id),
              ''
          )
        """
    )
    op.execute(
        """
        WITH ordered AS (
            SELECT id, ROW_NUMBER() OVER (PARTITION BY course_id ORDER BY id) - 1 AS ord
            FROM course_slots
        )
        UPDATE course_slots
        SET slot_order = (SELECT ord FROM ordered WHERE ordered.id = course_slots.id)
        """
    )


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    inspector = sa_inspect(bind)
    slot_cols = {c["name"] for c in inspector.get_columns("course_slots")}

    if "session_type" not in slot_cols:
        op.add_column(
            "course_slots",
            sa.Column("session_type", sa.String(length=16), server_default="class", nullable=False),
        )
    if "slot_order" not in slot_cols:
        op.add_column(
            "course_slots",
            sa.Column("slot_order", sa.Integer(), server_default="0", nullable=False),
        )
    if "instructor_id" not in slot_cols:
        op.add_column(
            "course_slots",
            sa.Column("instructor_id", sa.Integer(), nullable=True),
        )
        if is_pg:
            op.create_foreign_key(
                "fk_course_slots_instructor_id",
                "course_slots",
                "instructors",
                ["instructor_id"],
                ["id"],
            )

    op.create_index(
        "ix_course_slots_instructor_id",
        "course_slots",
        ["instructor_id"],
        unique=False,
        if_not_exists=True,
    )

    if is_pg:
        existing_checks = {c["name"] for c in inspector.get_check_constraints("course_slots")}
        if "ck_course_slots_session_type" not in existing_checks:
            op.create_check_constraint(
                "ck_course_slots_session_type",
                "course_slots",
                "session_type IN ('class', 'ps', 'lab')",
            )

    _backfill_course_slots(is_pg)


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    inspector = sa_inspect(bind)
    slot_cols = {c["name"] for c in inspector.get_columns("course_slots")}

    if is_pg:
        existing_checks = {c["name"] for c in inspector.get_check_constraints("course_slots")}
        if "ck_course_slots_session_type" in existing_checks:
            op.drop_constraint("ck_course_slots_session_type", "course_slots", type_="check")
        existing_fks = {fk["name"] for fk in inspector.get_foreign_keys("course_slots")}
        if "fk_course_slots_instructor_id" in existing_fks:
            op.drop_constraint("fk_course_slots_instructor_id", "course_slots", type_="foreignkey")

    op.drop_index("ix_course_slots_instructor_id", table_name="course_slots", if_exists=True)

    for col_name in ("instructor_id", "slot_order", "session_type"):
        if col_name in slot_cols:
            op.drop_column("course_slots", col_name)
