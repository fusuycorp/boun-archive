import type { SessionKind } from "./slots";
export type { SessionKind };

export interface Term {
  id: string;
  academic_year: string;
  semester_num: number;
  start_date?: string | null;
  end_date?: string | null;
  is_current?: boolean;
  has_schedule_slots?: boolean;
  has_assigned_rooms?: boolean;
}

export interface Department {
  kisaadi: string;
  bolum: string;
}

export interface Instructor {
  id: number;
  full_name: string;
}

export interface Room {
  id: number;
  name: string;
  building?: string;
  capacity?: number;
}

export interface CourseSlot {
  id?: number;
  course_id?: number;
  day_code?: string | null;
  slot_hour?: number | null;
  slot_title?: string | null;
  session_type?: SessionKind | null;
  slot_order?: number | null;
  room_id?: number | null;
  room_name?: string | null;
  room?: Room;
}

export interface Course {
  id: number;
  term_id: string;
  dept_kisaadi: string;
  course_code: string;
  section?: string | null;
  title?: string | null;
  instructor_id?: number | null;
  instructor_name?: string | null;
  instructor?: Instructor | null;
  credits?: number | null;
  ects?: number | null;
  delivery_method?: string | null;
  slots?: CourseSlot[];
}

export interface SearchCourseSlot {
  day_code: string;
  slot_hour: number;
  slot_title?: string | null;
  session_type?: SessionKind | null;
  slot_order?: number | null;
  room?: string | null;
  room_name?: string | null;
}

export interface SearchCourseHit {
  id: number;
  course_code: string;
  title: string;
  section?: string | null;
  term: string;
  department?: string | null;
  dept_code: string;
  instructor?: string | null;
  instructor_id?: number | null;
  credits?: number | null;
  ects?: number | null;
  delivery_method?: string | null;
  has_syllabus?: boolean;
  slots?: SearchCourseSlot[];
}

export interface GhostScheduleItem {
  day_code: string;
  slot_hour: number;
  room_name: string;
  building?: string | null;
  campus?: string | null;
  course_code: string;
  section?: string | null;
  dept_kisaadi: string;
  session_type?: SessionKind | null;
  slot_title?: string | null;
}

export type FacetDistribution = Record<string, Record<string, number>>;

export interface SearchResponse {
  hits: SearchCourseHit[];
  facetDistribution?: FacetDistribution;
  totalHits?: number;
  estimatedTotalHits?: number;
  processingTimeMs?: number;
  offset?: number;
  limit?: number;
}

export interface DepartmentUniqueCourse {
  course_code: string;
  title: string;
  terms: string[];
  latest_term?: string;
}

export interface DepartmentInstructor {
  id: number;
  full_name: string;
  last_term: string;
  course_count: number;
  total_semesters: number;
}

export interface InstructorPreferredSlot {
  day: string;
  hour: number;
  frequency: number;
}

export interface InstructorCourseSummary {
  course_code: string;
  title: string;
  sections: string[];
  terms_count: number;
  latest_term: string;
  total_offerings: number;
}

export interface InstructorHistoryItem {
  term: string;
  course_code: string;
  section?: string | null;
  title: string;
}

export interface InstructorLegacy {
  instructor_name: string;
  total_semesters_taught: number;
  total_courses_taught: number;
  most_frequent_courses: Record<string, number>;
  preferred_slots: InstructorPreferredSlot[];
  history: InstructorHistoryItem[];
  courses_summary?: InstructorCourseSummary[];
}

export interface DepartmentEvolution {
  years: string[];
  departments: Record<string, Record<string, number>>;
}

export interface SchedulingHeatmapSlot {
  day_code: string;
  slot_hour: number;
  count: number;
}

export interface QuotaSnapshot {
  id: number;
  term_id: string;
  course_code: string;
  section?: string | null;
  department?: string | null;
  status?: string | null;
  quota?: string | null;
  current?: string | null;
  quota_numeric?: number | null;
  current_numeric?: number | null;
  is_consent: boolean;
  is_unlimited: boolean;
  available?: number | null;
  captured_at: string;
}

export interface CourseChange {
  id: number;
  change_type: string;
  term_id: string;
  dept_kisaadi?: string;
  course_code: string;
  section?: string;
  timestamp: string;
  old_value?: string;
  new_value?: string;
  details?: string;
}

export interface CourseHistorySlot {
  day: string;
  hour: number;
  room: string;
  title?: string;
  session_type?: SessionKind | null;
  slot_order?: number | null;
}

export interface CourseHistoryItem {
  id: number;
  term_id: string;
  section?: string;
  title?: string;
  instructor?: string;
  instructor_id?: number | null;
  credits?: number;
  ects?: number;
  delivery_method?: string;
  has_syllabus?: boolean;
  syllabus_url?: string | null;
  desc_url?: string | null;
  slots: CourseHistorySlot[];
}

export interface FeedState {
  last_cursor?: string | null;
  updated_at?: string | null;
}

export interface UpstreamRunInfo {
  run_id?: string | null;
  term?: string | null;
  status?: string | null;
  total_courses?: number | null;
  completed_departments?: number | null;
  total_departments?: number | null;
  changes_detected?: number | null;
  completed_at?: string | null;
  started_at?: string | null;
  error_message?: string | null;
}

export interface SystemStatus {
  status: "healthy" | "stale" | "degraded" | (string & {});
  last_scraped_at?: string | null;
  last_sync_at?: string | null;
  latest_scrape_time?: string | null;
  upstream_scrape_time?: string | null;
  last_sync_time?: string | null;
  is_stale?: boolean;
  upstream_run?: UpstreamRunInfo | null;
  feeds?: Record<string, FeedState>;
}

export interface ScheduleOptimizationRequest {
  term_id: string;
  target_courses: string[];
  candidate_electives?: string[];
  num_electives_needed?: number;
  avoid_days?: string[];
  min_hour?: number;
  max_hour?: number;
  max_campus_days?: number | null;
  max_results?: number;
}

export interface TimetableSection {
  id?: number | null;
  course_code: string;
  section: string;
  title?: string | null;
  instructor?: string | null;
  credits?: number | null;
  ects?: number | null;
  slots: SearchCourseSlot[];
}

export interface TimetableCombination {
  score: number;
  total_credits: number;
  total_ects: number;
  campus_days: string[];
  total_gap_hours: number;
  sections: TimetableSection[];
}

export interface ScheduleOptimizationResponse {
  term_id: string;
  success: boolean;
  total_combinations_found: number;
  combinations: TimetableCombination[];
  message?: string | null;
}

export interface CourseCatalogInfo {
  course_code: string;
  found: boolean;
  title?: string | null;
  en_url?: string | null;
  tr_url?: string | null;
  en_text?: string | null;
  tr_text?: string | null;
  canonical_text?: string | null;
  updated_at?: string | null;
}

export interface CourseSyllabusDetail {
  course_id: number;
  term_id: string;
  course_code: string;
  section?: string | null;
  has_syllabus: boolean;
  syllabus_url?: string | null;
  desc_url?: string | null;
  syllabus_text: string;
}

export type StatusFetchState = "loading" | "ready" | "error";
export type FreshnessStatusClass = "emerald" | "amber" | "rose" | "slate";

export interface ScrapeFreshnessView {
  text: string;
  statusClass: FreshnessStatusClass;
  tooltip: string;
}

export interface QuotaPresentation {
  badgeText: string;
  badgeTone: "emerald" | "sky" | "amber" | "rose";
  availableText: string;
  availableTone: "emerald" | "sky" | "amber" | "muted";
}

export function parseUtcTimestamp(ts?: string | null): Date | null {
  if (!ts) return null;
  const trimmed = ts.trim();
  if (!trimmed) return null;
  const normalized = trimmed.replace(/^(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})/, "$1T$2");
  const hasTz = /(?:Z|[+-]\d{2}(?::?\d{2})?)$/i.test(normalized);
  const iso = normalized.includes("T") && !hasTz ? `${normalized}Z` : normalized;
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? null : date;
}

export function computeScrapeFreshness(
  systemStatus: SystemStatus | null,
  fetchState: StatusFetchState,
  now: Date = new Date()
): ScrapeFreshnessView {
  if (!systemStatus) {
    if (fetchState === "error") {
      return {
        text: "Scraped: Offline",
        statusClass: "rose",
        tooltip: "Unable to reach archive status endpoint"
      };
    }
    return {
      text: "Scraped: Checking...",
      statusClass: "slate",
      tooltip: "Checking upstream portal scrape status..."
    };
  }

  const isDegraded = systemStatus.status === "degraded";
  const runStatus = systemStatus.upstream_run?.status?.trim().toLowerCase();
  const degradedTone: FreshnessStatusClass = runStatus === "failed" ? "rose" : "amber";
  const runDetail = systemStatus.upstream_run?.error_message
    ? ` (${runStatus || "degraded"}: ${systemStatus.upstream_run.error_message})`
    : runStatus
      ? ` (${runStatus})`
      : "";

  const ts =
    systemStatus.last_scraped_at ||
    systemStatus.upstream_scrape_time ||
    systemStatus.latest_scrape_time;

  if (!ts) {
    if (isDegraded) {
      return {
        text: "Scraped: Degraded",
        statusClass: degradedTone,
        tooltip: `Upstream portal scrape degraded${runDetail}`
      };
    }
    return {
      text: "Scraped: Unknown",
      statusClass: "slate",
      tooltip: "No recorded portal scrape run available"
    };
  }

  const date = parseUtcTimestamp(ts);
  if (!date) {
    return {
      text: isDegraded ? `Scraped: ${ts} (Degraded)` : `Scraped: ${ts}`,
      statusClass: isDegraded ? degradedTone : "slate",
      tooltip: `Scrape timestamp: ${ts}${isDegraded ? `\nStatus: Degraded${runDetail}` : ""}`
    };
  }

  const diffMs = now.getTime() - date.getTime();
  const diffSecs = Math.floor(diffMs / 1000);
  const diffMins = Math.floor(diffSecs / 60);
  const diffHours = Math.floor(diffMins / 60);
  const diffDays = Math.floor(diffHours / 24);

  let relativeText = "Scraped just now";
  if (diffSecs >= -60 && diffSecs < 60) {
    relativeText = "Scraped just now";
  } else if (diffMins >= 1 && diffMins < 60) {
    relativeText = `Scraped ${diffMins}m ago`;
  } else if (diffHours >= 1 && diffHours < 24) {
    relativeText = `Scraped ${diffHours}h ago`;
  } else if (diffDays >= 1 && diffDays < 7) {
    relativeText = `Scraped ${diffDays}d ago`;
  } else {
    relativeText = `Scraped ${date.toLocaleDateString("en-US", { month: "short", day: "numeric" })}`;
  }

  let statusClass: FreshnessStatusClass = "emerald";
  if (isDegraded) {
    statusClass = runStatus === "failed" || diffHours >= 24 ? "rose" : "amber";
  } else if (systemStatus.is_stale || diffHours >= 24) {
    statusClass = "rose";
  } else if (diffHours >= 6) {
    statusClass = "amber";
  }

  const portalTime = date.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZoneName: "short"
  });
  const syncTs = systemStatus.last_sync_at || systemStatus.last_sync_time;
  const syncDate = parseUtcTimestamp(syncTs);
  const syncTime = syncDate
    ? syncDate.toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit", timeZoneName: "short" })
    : syncTs || "Active";

  const statusSuffix = isDegraded
    ? ` (Degraded${runDetail})`
    : systemStatus.is_stale
      ? " (Stale >24h)"
      : "";
  const tooltip = `Last Scraper Run: ${portalTime} (${relativeText})\nArchive Sync: ${syncTime}${statusSuffix}`;

  return {
    text: isDegraded ? `${relativeText} (Degraded)` : relativeText,
    statusClass,
    tooltip
  };
}

export function formatQuotaPresentation(
  q: Pick<QuotaSnapshot, "status" | "available" | "is_consent" | "is_unlimited">
): QuotaPresentation {
  const cleanStatus = q.status?.trim() || "";
  const lowerStatus = cleanStatus.toLowerCase();

  if (q.is_unlimited) {
    const badgeText =
      cleanStatus && lowerStatus !== "full" && lowerStatus !== "closed" ? cleanStatus : "Unlimited";
    return {
      badgeText,
      badgeTone: "sky",
      availableText: "∞",
      availableTone: "sky"
    };
  }

  if (q.is_consent && q.available == null) {
    const badgeText =
      cleanStatus && lowerStatus !== "full" && lowerStatus !== "closed" ? cleanStatus : "Consent";
    return {
      badgeText,
      badgeTone: "amber",
      availableText: "—",
      availableTone: "amber"
    };
  }

  if (lowerStatus === "open" || (q.available ?? 0) > 0) {
    return {
      badgeText: cleanStatus || "Open",
      badgeTone: "emerald",
      availableText: q.available != null ? String(q.available) : "—",
      availableTone: q.available != null && q.available > 0 ? "emerald" : "muted"
    };
  }

  return {
    badgeText: cleanStatus || "Full",
    badgeTone: "rose",
    availableText: q.available != null ? String(q.available) : "—",
    availableTone: "muted"
  };
}

export function normalizeCourseCodeChip(raw: string): string {
  const cleaned = raw.trim().replace(/\s+/g, " ").toUpperCase();
  if (!cleaned) return "";
  const match = cleaned.match(/^([A-ZÇĞİÖŞÜ]{2,10})\s*(\d+[A-Z0-9]*)$/);
  return match ? `${match[1]} ${match[2]}` : cleaned;
}

export function normalizeCourseCodeList(raw: string | string[]): string[] {
  const items = Array.isArray(raw) ? raw : raw.split(",");
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of items) {
    const normalized = normalizeCourseCodeChip(item);
    if (!normalized) continue;
    const compact = normalized.replace(/\s+/g, "");
    if (seen.has(compact)) continue;
    seen.add(compact);
    out.push(normalized);
  }
  return out;
}



