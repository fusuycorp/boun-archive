from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import relationship

from .database import Base


class Term(Base):
    __tablename__ = "terms"
    id = Column(String(20), primary_key=True)
    academic_year = Column(String(9), nullable=False)
    semester_num = Column(Integer, nullable=False)
    courses = relationship("Course", back_populates="term")

class Department(Base):
    __tablename__ = "departments"
    kisaadi = Column(String(16), primary_key=True)
    bolum = Column(String(100), nullable=False)
    courses = relationship("Course", back_populates="department")

class Instructor(Base):
    __tablename__ = "instructors"
    id = Column(Integer, primary_key=True)
    full_name = Column(String(255), unique=True, nullable=False)
    courses = relationship("Course", back_populates="instructor")

class Room(Base):
    __tablename__ = "rooms"
    id = Column(Integer, primary_key=True)
    name = Column(String(100), unique=True, nullable=False)
    building = Column(String(50))
    capacity = Column(Integer)
    slots = relationship("CourseSlot", back_populates="room")

class Course(Base):
    __tablename__ = "courses"
    __table_args__ = (
        Index("idx_courses_term_dept", "term_id", "dept_kisaadi"),
        Index("idx_courses_dept_term", "dept_kisaadi", "term_id"),
        Index("idx_courses_instructor_term", "instructor_id", "term_id"),
        UniqueConstraint(
            "term_id",
            "dept_kisaadi",
            "course_code",
            "section",
            name="uq_courses_term_dept_code_section",
            postgresql_nulls_not_distinct=True,
        ),
    )
    id = Column(Integer, primary_key=True)
    term_id = Column(String(20), ForeignKey("terms.id"))
    dept_kisaadi = Column(String(16), ForeignKey("departments.kisaadi"))
    course_code = Column(String(32), nullable=False, index=True)
    section = Column(String(10))
    title = Column(String(255))
    instructor_id = Column(Integer, ForeignKey("instructors.id"))
    credits = Column(Numeric(4, 1, asdecimal=False))
    ects = Column(Numeric(4, 1, asdecimal=False))
    delivery_method = Column(String(100))
    desc_url = Column(Text, nullable=True)
    syllabus_url = Column(Text, nullable=True)
    syllabus_hash = Column(String(64), nullable=True)
    syllabus_text = Column(Text, nullable=True)
    has_syllabus = Column(Boolean, default=False, server_default="false", nullable=False)

    term = relationship("Term", back_populates="courses")
    department = relationship("Department", back_populates="courses")
    instructor = relationship("Instructor", back_populates="courses", lazy="joined")
    slots = relationship(
        "CourseSlot",
        back_populates="course",
        lazy="selectin",
        order_by="CourseSlot.slot_order",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

class CourseSlot(Base):
    __tablename__ = "course_slots"
    __table_args__ = (
        CheckConstraint("session_type IN ('class', 'ps', 'lab')", name="ck_course_slots_session_type"),
        Index("idx_slots_course_room", "course_id", "room_id"),
        Index("idx_slots_day_hour", "day_code", "slot_hour"),
    )
    id = Column(Integer, primary_key=True)
    course_id = Column(Integer, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False)
    day_code = Column(String(10))
    slot_hour = Column(Integer, index=True)
    slot_title = Column(String(255))
    session_type = Column(String(16), nullable=False, default="class", server_default="class")
    slot_order = Column(Integer, nullable=False, default=0, server_default="0")
    room_id = Column(Integer, ForeignKey("rooms.id"), index=True)
    instructor_id = Column(Integer, ForeignKey("instructors.id"), nullable=True, index=True)

    course = relationship("Course", back_populates="slots")
    room = relationship("Room", back_populates="slots", lazy="joined")
    instructor = relationship("Instructor", lazy="select")

    @property
    def room_name(self) -> str:
        return self.room.name if self.room else "N/A"

class QuotaSnapshot(Base):
    __tablename__ = "quota_snapshots"
    __table_args__ = (
        Index("idx_quota_code_term_captured", "course_code", "term_id", "captured_at"),
        UniqueConstraint(
            "term_id",
            "course_code",
            "section",
            "department",
            "captured_at",
            name="uq_quota_snapshot_entry",
            postgresql_nulls_not_distinct=True,
        ),
    )
    id = Column(Integer, primary_key=True)
    term_id = Column(String(20), ForeignKey("terms.id"), index=True)
    course_code = Column(String(32), nullable=False)
    section = Column(String(10))
    department = Column(String(150))
    status = Column(String(50))
    quota = Column(String(32))
    current = Column(String(32))
    quota_numeric = Column(Integer, nullable=True)
    current_numeric = Column(Integer, nullable=True)
    is_consent = Column(Boolean, default=False, server_default="false")
    is_unlimited = Column(Boolean, default=False, server_default="false")
    available = Column(Integer, nullable=True)
    captured_at = Column(String(50), nullable=False, index=True)

class CourseChange(Base):
    __tablename__ = "course_changes"
    __table_args__ = (
        Index("idx_changes_code_timestamp", "course_code", "timestamp"),
    )
    id = Column(Integer, primary_key=True)
    change_type = Column(String(32), nullable=False, index=True)
    term_id = Column(String(20), nullable=False, index=True)
    dept_kisaadi = Column(String(16), index=True)
    course_code = Column(String(32), nullable=False)
    section = Column(String(10))
    timestamp = Column(String(50), nullable=False, index=True)
    old_value = Column(Text, nullable=True)
    new_value = Column(Text, nullable=True)
    details = Column(Text, nullable=True)


class CourseCatalog(Base):
    """Canonical EN/TR university catalog descriptions keyed by normalized course code."""

    __tablename__ = "course_catalog"
    course_code = Column(String(32), primary_key=True)
    title = Column(String(255), nullable=True)
    en_url = Column(Text, nullable=True)
    tr_url = Column(Text, nullable=True)
    en_text = Column(Text, nullable=True)
    tr_text = Column(Text, nullable=True)
    canonical_text = Column(Text, nullable=True)
    content_hash = Column(String(64), nullable=True)
    updated_at = Column(String(50), nullable=True)

class SyncState(Base):
    __tablename__ = "sync_state"
    feed_name = Column(String(50), primary_key=True)
    last_cursor = Column(Text, nullable=True)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


