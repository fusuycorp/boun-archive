import { isInterCampusCommute, resolveRoomLocation } from "./campus";

export type SessionKind = "class" | "ps" | "lab";

export const SESSION_KIND_ORDER: Readonly<Record<SessionKind, number>> = {
  class: 0,
  ps: 1,
  lab: 2
};

export const DAY_ORDER: Readonly<Record<string, number>> = {
  M: 0,
  T: 1,
  W: 2,
  Th: 3,
  F: 4,
  St: 5,
  Su: 6
};

export interface SessionKindMeta {
  kind: SessionKind;
  label: string;
  shortLabel: string;
  icalTag: string | null;
  badgeClass: string;
  cellClass: string;
  chipClass: string;
}

export const SESSION_KIND_META: Readonly<Record<SessionKind, SessionKindMeta>> = {
  class: {
    kind: "class",
    label: "Class",
    shortLabel: "Class",
    icalTag: null,
    badgeClass:
      "bg-[#002d72]/10 border-[#002d72]/25 text-[#002d72] dark:bg-[#8cc8ea]/15 dark:border-[#8cc8ea]/30 dark:text-[#8cc8ea]",
    cellClass:
      "bg-[#002d72]/10 border-[#002d72]/20 text-[#002d72] dark:bg-[#8cc8ea]/15 dark:border-[#8cc8ea]/30 dark:text-[#8cc8ea]",
    chipClass:
      "bg-[#002d72]/10 border-[#002d72]/20 text-[#002d72] dark:bg-[#8cc8ea]/15 dark:border-[#8cc8ea]/30 dark:text-[#8cc8ea]"
  },
  ps: {
    kind: "ps",
    label: "P.S.",
    shortLabel: "P.S.",
    icalTag: "[P.S.]",
    badgeClass:
      "bg-amber-500/15 border-amber-500/35 text-amber-900 dark:bg-amber-500/20 dark:border-amber-500/40 dark:text-amber-200",
    cellClass:
      "bg-amber-500/15 border-amber-500/35 text-amber-950 dark:bg-amber-500/20 dark:border-amber-500/40 dark:text-amber-200",
    chipClass:
      "bg-amber-500/15 border-amber-500/35 text-amber-900 dark:bg-amber-500/20 dark:border-amber-500/40 dark:text-amber-200"
  },
  lab: {
    kind: "lab",
    label: "Lab",
    shortLabel: "Lab",
    icalTag: "[Lab]",
    badgeClass:
      "bg-teal-500/15 border-teal-600/30 text-teal-900 dark:bg-teal-500/20 dark:border-teal-500/40 dark:text-teal-200",
    cellClass:
      "bg-teal-500/15 border-teal-600/30 text-teal-950 dark:bg-teal-500/20 dark:border-teal-500/40 dark:text-teal-200",
    chipClass:
      "bg-teal-500/15 border-teal-600/30 text-teal-900 dark:bg-teal-500/20 dark:border-teal-500/40 dark:text-teal-200"
  }
};

const EXPLICIT_SESSION_KINDS = new Set<string>(["class", "ps", "lab"]);
const ROOM_PLACEHOLDERS = new Set<string>(["N/A", "TBA", "UNKNOWN", "UNASSIGNED", "NONE", "NULL", "-"]);
const PS_LABEL_RE = /^(?:p\.?\s*s\.?|problem\s+session|uygulama)(?:\s*\d+)?$/i;
const LAB_LABEL_RE = /^(?:lab(?:oratory|oratuvar)?\.?)(?:\s*\d+)?$/i;

function foldAscii(raw: string): string {
  return raw
    .trim()
    .replace(/[İIı]/g, "i")
    .replace(/[Şş]/g, "s")
    .replace(/[Ğğ]/g, "g")
    .replace(/[Üü]/g, "u")
    .replace(/[Öö]/g, "o")
    .replace(/[Çç]/g, "c")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/\s+/g, " ")
    .toLowerCase();
}

/**
 * Classifies a slot into the canonical SessionKind union.
 * Trusts explicit backend `session_type` first; only falls back to strict
 * full-label matching for legacy API / localStorage payloads.
 */
export function normalizeSessionKind(
  sessionType?: string | null,
  rawTitle?: string | null,
  courseTitle?: string | null
): SessionKind {
  if (typeof sessionType === "string") {
    const clean = sessionType.trim().toLowerCase();
    if (EXPLICIT_SESSION_KINDS.has(clean)) {
      return clean as SessionKind;
    }
  }

  if (typeof rawTitle !== "string" || !rawTitle.trim()) {
    return "class";
  }

  const foldedTitle = foldAscii(rawTitle);
  if (typeof courseTitle === "string" && courseTitle.trim()) {
    if (foldedTitle === foldAscii(courseTitle)) {
      return "class";
    }
  }

  if (PS_LABEL_RE.test(foldedTitle)) return "ps";
  if (LAB_LABEL_RE.test(foldedTitle)) return "lab";
  return "class";
}

/**
 * Extracts an exact per-slot room name without fabricating or forward-filling.
 * Returns null when the room is absent or a placeholder (N/A, TBA, etc.).
 */
export function normalizeRoomName(
  roomName?: string | null,
  room?: string | { name?: string | null; building?: string | null } | null
): string | null {
  const candidates: Array<string | null | undefined> = [
    typeof roomName === "string" ? roomName : null,
    typeof room === "string" ? room : room && typeof room === "object" ? room.name : null
  ];

  for (const candidate of candidates) {
    if (typeof candidate !== "string") continue;
    const trimmed = candidate.trim();
    if (!trimmed) continue;
    if (ROOM_PLACEHOLDERS.has(trimmed.toUpperCase())) return null;
    return trimmed;
  }
  return null;
}

export function formatRoomDisplay(room?: string | null): string {
  return normalizeRoomName(room) ?? "TBA";
}

export interface RawSlotInput {
  id?: number | null;
  day_code?: string | null;
  day?: string | null;
  slot_hour?: number | null;
  hour?: number | null;
  session_type?: string | null;
  kind?: string | null;
  slot_title?: string | null;
  title?: string | null;
  room_name?: string | null;
  room?: string | { name?: string | null; building?: string | null } | null;
  building?: string | null;
  slot_order?: number | null;
  disabled?: boolean | null;
}

export interface NormalizedSlot {
  id: number | null;
  day: string;
  hour: number;
  kind: SessionKind;
  room: string | null;
  building: string;
  campus: string;
  slotOrder: number;
  rawTitle: string | null;
  disabled: boolean;
}

export function normalizeSlot(
  raw: RawSlotInput | null | undefined,
  fallbackOrder = 0,
  courseTitle?: string | null
): NormalizedSlot | null {
  if (!raw || typeof raw !== "object") return null;

  const day = (raw.day_code ?? raw.day ?? "").trim();
  const rawHour = raw.slot_hour ?? raw.hour;
  const hour = typeof rawHour === "number" ? rawHour : Number(rawHour);

  if (!day || !Number.isInteger(hour) || hour < 1 || hour > 14) {
    return null;
  }

  const rawTitle = (raw.slot_title ?? raw.title ?? null)?.trim() || null;
  const kind = normalizeSessionKind(raw.session_type ?? raw.kind, rawTitle, courseTitle);
  const room = normalizeRoomName(raw.room_name, raw.room);
  const explicitBuilding =
    raw.building ?? (raw.room && typeof raw.room === "object" ? raw.room.building : null) ?? null;
  const loc = room
    ? resolveRoomLocation(room, explicitBuilding)
    : { building: explicitBuilding?.trim() || "Unassigned", campus: "Other" };
  const slotOrder =
    typeof raw.slot_order === "number" && Number.isFinite(raw.slot_order)
      ? raw.slot_order
      : fallbackOrder;

  return {
    id: typeof raw.id === "number" && Number.isFinite(raw.id) ? raw.id : null,
    day,
    hour,
    kind,
    room,
    building: loc.building,
    campus: loc.campus,
    slotOrder,
    rawTitle,
    disabled: Boolean(raw.disabled)
  };
}

export function sortSlotsCanonically<T extends RawSlotInput>(
  slots: readonly T[],
  courseTitle?: string | null
): T[] {
  const hasExplicitOrder = slots.some(
    (s) => typeof s.slot_order === "number" && Number.isFinite(s.slot_order) && s.slot_order > 0
  );

  return slots
    .map((slot, idx) => ({
      slot,
      idx,
      order:
        typeof slot.slot_order === "number" && Number.isFinite(slot.slot_order)
          ? slot.slot_order
          : idx,
      kind: normalizeSessionKind(slot.session_type ?? slot.kind, slot.slot_title ?? slot.title, courseTitle),
      day: (slot.day_code ?? slot.day ?? "").trim(),
      hour: Number(slot.slot_hour ?? slot.hour ?? 0)
    }))
    .sort((a, b) => {
      if (hasExplicitOrder && a.order !== b.order) return a.order - b.order;
      const kindDiff = SESSION_KIND_ORDER[a.kind] - SESSION_KIND_ORDER[b.kind];
      if (kindDiff !== 0) return kindDiff;
      const dayDiff = (DAY_ORDER[a.day] ?? 99) - (DAY_ORDER[b.day] ?? 99);
      if (dayDiff !== 0) return dayDiff;
      if (a.hour !== b.hour) return a.hour - b.hour;
      return a.idx - b.idx;
    })
    .map((entry) => entry.slot);
}

/**
 * Uniquely keys a planner slot for disabled-state preservation across reloads,
 * preventing same-hour alternate P.S./Lab slots from colliding.
 */
export function buildDisabledSlotKey(
  slot: RawSlotInput,
  courseTitle?: string | null
): string {
  const day = (slot.day_code ?? slot.day ?? "").trim();
  const hour = Number(slot.slot_hour ?? slot.hour ?? 0);
  const kind = normalizeSessionKind(slot.session_type ?? slot.kind, slot.slot_title ?? slot.title, courseTitle);
  const room = (normalizeRoomName(slot.room_name, slot.room) ?? "").toUpperCase();
  return `${day}_${hour}_${kind}_${room}`;
}

export interface PlannerCourseLike {
  id?: number | string | null;
  course_code: string;
  section?: string | null;
  title?: string | null;
  slots?: RawSlotInput[] | null;
}

export interface ScheduledMatrixEntry<TCourse extends PlannerCourseLike = PlannerCourseLike> {
  course: TCourse;
  session_kind: SessionKind;
  room_name: string | null;
  building: string;
  campus: string;
  slot_order: number;
}

/**
 * Builds the weekly timetable matrix strictly from exact per-slot room and session kind data.
 * Never forward-fills missing rooms across hours or across Class/P.S./Lab boundaries.
 */
export function buildScheduleMatrix<TCourse extends PlannerCourseLike>(
  courses: readonly TCourse[]
): Map<string, ScheduledMatrixEntry<TCourse>[]> {
  const map = new Map<string, ScheduledMatrixEntry<TCourse>[]>();

  for (const course of courses) {
    if (!course || !Array.isArray(course.slots)) continue;
    for (let i = 0; i < course.slots.length; i++) {
      const raw = course.slots[i];
      if (!raw || raw.disabled) continue;
      const norm = normalizeSlot(raw, i, course.title);
      if (!norm) continue;

      const key = `${norm.day}_${norm.hour}`;
      const entry: ScheduledMatrixEntry<TCourse> = {
        course,
        session_kind: norm.kind,
        room_name: norm.room,
        building: norm.building,
        campus: norm.campus,
        slot_order: norm.slotOrder
      };
      const existing = map.get(key);
      if (existing) existing.push(entry);
      else map.set(key, [entry]);
    }
  }

  return map;
}

export interface CommuteRisk {
  day: string;
  hourFrom: number;
  hourTo: number;
  courseFrom: string;
  sectionFrom: string;
  kindFrom: SessionKind;
  roomFrom: string;
  campusFrom: string;
  courseTo: string;
  sectionTo: string;
  kindTo: SessionKind;
  roomTo: string;
  campusTo: string;
}

const ALL_DAYS = ["M", "T", "W", "Th", "F", "St", "Su"] as const;

export function computeCommuteRisks<TCourse extends PlannerCourseLike>(
  scheduleMatrix: Map<string, ScheduledMatrixEntry<TCourse>[]>,
  days: readonly string[] = ALL_DAYS
): CommuteRisk[] {
  const risks: CommuteRisk[] = [];

  for (const day of days) {
    for (let h = 1; h < 14; h++) {
      const fromEntries = scheduleMatrix.get(`${day}_${h}`) || [];
      const toEntries = scheduleMatrix.get(`${day}_${h + 1}`) || [];
      for (const fromE of fromEntries) {
        for (const toE of toEntries) {
          if (isInterCampusCommute(fromE.campus, toE.campus)) {
            risks.push({
              day,
              hourFrom: h,
              hourTo: h + 1,
              courseFrom: fromE.course.course_code,
              sectionFrom: (fromE.course.section || "").trim(),
              kindFrom: fromE.session_kind,
              roomFrom: fromE.room_name ?? "TBA",
              campusFrom: fromE.campus,
              courseTo: toE.course.course_code,
              sectionTo: (toE.course.section || "").trim(),
              kindTo: toE.session_kind,
              roomTo: toE.room_name ?? "TBA",
              campusTo: toE.campus
            });
          }
        }
      }
    }
  }

  return risks;
}

export function commuteRiskKey(r: CommuteRisk, idx: number): string {
  return `${r.day}-${r.hourFrom}-${r.courseFrom}.${r.sectionFrom}-${r.kindFrom}-${r.roomFrom}-${r.courseTo}.${r.sectionTo}-${r.kindTo}-${r.roomTo}-${idx}`;
}
