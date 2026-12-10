-- Target PostgreSQL Schema for BOUN Archive
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE IF NOT EXISTS terms (
    id VARCHAR(20) PRIMARY KEY,
    academic_year VARCHAR(9) NOT NULL,
    semester_num INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS departments (
    kisaadi VARCHAR(16) PRIMARY KEY,
    bolum VARCHAR(100) NOT NULL
);

CREATE TABLE IF NOT EXISTS instructors (
    id SERIAL PRIMARY KEY,
    full_name VARCHAR(255) UNIQUE NOT NULL
);

CREATE TABLE IF NOT EXISTS rooms (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) UNIQUE NOT NULL,
    building VARCHAR(50),
    capacity INTEGER
);

CREATE TABLE IF NOT EXISTS courses (
    id SERIAL PRIMARY KEY,
    term_id VARCHAR(20) REFERENCES terms(id),
    dept_kisaadi VARCHAR(16) REFERENCES departments(kisaadi),
    course_code VARCHAR(32) NOT NULL,
    section VARCHAR(10),
    title VARCHAR(255),
    instructor_id INTEGER REFERENCES instructors(id),
    credits NUMERIC(4, 1),
    ects NUMERIC(4, 1),
    delivery_method VARCHAR(100),
    CONSTRAINT uq_courses_term_dept_code_section UNIQUE NULLS NOT DISTINCT (term_id, dept_kisaadi, course_code, section)
);

CREATE TABLE IF NOT EXISTS course_slots (
    id SERIAL PRIMARY KEY,
    course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    day_code VARCHAR(10),
    slot_hour INTEGER,
    slot_title VARCHAR(255),
    session_type VARCHAR(16) NOT NULL DEFAULT 'class' CHECK (session_type IN ('class', 'ps', 'lab')),
    slot_order INTEGER NOT NULL DEFAULT 0,
    room_id INTEGER REFERENCES rooms(id),
    instructor_id INTEGER REFERENCES instructors(id)
);

-- Indices for performance
CREATE INDEX IF NOT EXISTS idx_courses_term ON courses(term_id);
CREATE INDEX IF NOT EXISTS idx_courses_dept ON courses(dept_kisaadi);
CREATE INDEX IF NOT EXISTS idx_courses_term_dept ON courses(term_id, dept_kisaadi);
CREATE INDEX IF NOT EXISTS idx_courses_code ON courses(course_code);
CREATE INDEX IF NOT EXISTS idx_courses_code_upper ON courses(UPPER(course_code));
CREATE INDEX IF NOT EXISTS idx_courses_instructor ON courses(instructor_id);
CREATE INDEX IF NOT EXISTS idx_courses_lookup ON courses(term_id, course_code, section);
CREATE INDEX IF NOT EXISTS idx_slots_course ON course_slots(course_id);
CREATE INDEX IF NOT EXISTS idx_slots_room ON course_slots(room_id);
CREATE INDEX IF NOT EXISTS idx_slots_course_room ON course_slots(course_id, room_id);
CREATE INDEX IF NOT EXISTS idx_courses_title_trgm ON courses USING gin (title gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_courses_code_trgm ON courses USING gin (course_code gin_trgm_ops);

CREATE TABLE IF NOT EXISTS quota_snapshots (
    id SERIAL PRIMARY KEY,
    term_id VARCHAR(20) REFERENCES terms(id),
    course_code VARCHAR(32) NOT NULL,
    section VARCHAR(10),
    department VARCHAR(150),
    status VARCHAR(50),
    quota VARCHAR(32),
    current VARCHAR(32),
    quota_numeric INTEGER,
    current_numeric INTEGER,
    is_consent BOOLEAN DEFAULT FALSE,
    is_unlimited BOOLEAN DEFAULT FALSE,
    available INTEGER,
    captured_at VARCHAR(50) NOT NULL,
    CONSTRAINT uq_quota_snapshot_entry UNIQUE NULLS NOT DISTINCT (term_id, course_code, section, department, captured_at)
);

CREATE INDEX IF NOT EXISTS idx_quota_term ON quota_snapshots(term_id);
CREATE INDEX IF NOT EXISTS idx_quota_code ON quota_snapshots(course_code);
CREATE INDEX IF NOT EXISTS idx_quota_code_upper ON quota_snapshots(UPPER(course_code));
CREATE INDEX IF NOT EXISTS idx_quota_captured_at ON quota_snapshots(captured_at);
CREATE INDEX IF NOT EXISTS idx_quota_course_captured ON quota_snapshots(course_code, captured_at);
CREATE INDEX IF NOT EXISTS idx_quota_code_term_captured ON quota_snapshots(course_code, term_id, captured_at DESC);

CREATE TABLE IF NOT EXISTS course_changes (
    id SERIAL PRIMARY KEY,
    change_type VARCHAR(32) NOT NULL,
    term_id VARCHAR(20) NOT NULL,
    dept_kisaadi VARCHAR(16),
    course_code VARCHAR(32) NOT NULL,
    section VARCHAR(10),
    timestamp VARCHAR(50) NOT NULL,
    old_value TEXT,
    new_value TEXT,
    details TEXT
);

CREATE INDEX IF NOT EXISTS idx_changes_term ON course_changes(term_id);
CREATE INDEX IF NOT EXISTS idx_changes_code ON course_changes(course_code);
CREATE INDEX IF NOT EXISTS idx_changes_code_upper ON course_changes(UPPER(course_code));
CREATE INDEX IF NOT EXISTS idx_changes_timestamp ON course_changes(timestamp);
CREATE INDEX IF NOT EXISTS idx_changes_code_timestamp ON course_changes(course_code, timestamp DESC);

CREATE TABLE IF NOT EXISTS sync_state (
    feed_name VARCHAR(50) PRIMARY KEY,
    last_cursor TEXT,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
