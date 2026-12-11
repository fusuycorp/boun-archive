import { describe, it, expect, mock } from "bun:test";
import {
  buildDisabledSlotKey,
  buildScheduleMatrix,
  commuteRiskKey,
  computeCommuteRisks,
  formatRoomDisplay,
  normalizeRoomName,
  normalizeSessionKind,
  normalizeSlot,
  SESSION_KIND_META,
  sortSlotsCanonically
} from "../src/lib/slots";
import { generateICS } from "../src/lib/ical";
import { generateCourseJsonLd } from "../src/lib/semantic";
import { safeParsePlannerCourses } from "../src/lib/schemas/planner";
import {
  computeScrapeFreshness,
  formatQuotaPresentation,
  normalizeCourseCodeChip,
  normalizeCourseCodeList,
  parseUtcTimestamp,
  type CourseHistoryItem,
  type Term
} from "../src/lib/types";
import {
  compareLocaleTr,
  compareSortValues,
  compileFoldedQuery,
  foldAscii,
  formatUtcTimestamp,
  matchesFoldedFields,
  matchesFoldedQuery,
  matchRequestedTerm,
  sanitizeObikasUrl,
  selectDefaultTerm
} from "../src/lib/utils";

const mockModule = (mock as unknown as { module: (id: string, factory: () => unknown) => void }).module;

mockModule("$env/dynamic/public", () => ({
  env: {
    PUBLIC_API_URL: "http://localhost/api",
    PUBLIC_BASE_URL: "https://bountools.com"
  }
}));

mockModule("$env/dynamic/private", () => ({
  env: {
    INTERNAL_API_URL: "http://backend:8000"
  }
}));

mockModule("$app/environment", () => ({
  browser: false
}));

describe("Canonical SessionKind Classification & Slot Normalization", () => {
  it("trusts explicit backend session_type over raw slot_title", () => {
    expect(normalizeSessionKind("ps", "INFORMATION TECHNOLOGY INFRASTRUCTURES")).toBe("ps");
    expect(normalizeSessionKind("lab", "SOME TITLE")).toBe("lab");
    expect(normalizeSessionKind("class", "P.S.")).toBe("class");
    expect(normalizeSessionKind("PS", null)).toBe("ps");
    expect(normalizeSessionKind("LAB", null)).toBe("lab");
  });

  it("classifies pure P.S. and Lab labels accurately for legacy payloads", () => {
    expect(normalizeSessionKind(null, "P.S.")).toBe("ps");
    expect(normalizeSessionKind(null, "PS")).toBe("ps");
    expect(normalizeSessionKind(null, "P.S. 1")).toBe("ps");
    expect(normalizeSessionKind(null, "Problem Session")).toBe("ps");
    expect(normalizeSessionKind(null, "Uygulama")).toBe("ps");
    expect(normalizeSessionKind(null, "UYGULAMA 2")).toBe("ps");

    expect(normalizeSessionKind(null, "LAB")).toBe("lab");
    expect(normalizeSessionKind(null, "LAB2")).toBe("lab");
    expect(normalizeSessionKind(null, "Lab 1")).toBe("lab");
    expect(normalizeSessionKind(null, "Laboratory")).toBe("lab");
    expect(normalizeSessionKind(null, "Laboratuvar")).toBe("lab");
  });

  it("never misclassifies course titles containing PS or LAB substrings as P.S. or Lab", () => {
    expect(normalizeSessionKind(null, "PSYCHOLOGY")).toBe("class");
    expect(normalizeSessionKind(null, "INTRODUCTION TO PSYCHOLOGY", "INTRODUCTION TO PSYCHOLOGY")).toBe("class");
    expect(normalizeSessionKind(null, "GENERAL CHEMISTRY LABORATORY", "GENERAL CHEMISTRY LABORATORY")).toBe("class");
    expect(normalizeSessionKind(null, "WORKSHOPS IN DESIGN")).toBe("class");
    expect(normalizeSessionKind(null, "COLLABORATIVE SYSTEMS")).toBe("class");
    expect(normalizeSessionKind(null, "INFORMATION TECHNOLOGY INFRASTRUCTURES")).toBe("class");
  });

  it("keeps P.S., Lab, and Class presentation metadata strictly distinct (P.S. never labeled Lab)", () => {
    expect(SESSION_KIND_META.class.label).toBe("Class");
    expect(SESSION_KIND_META.ps.label).toBe("P.S.");
    expect(SESSION_KIND_META.ps.shortLabel).toBe("P.S.");
    expect(SESSION_KIND_META.ps.label).not.toContain("Lab");
    expect(SESSION_KIND_META.lab.label).toBe("Lab");
    expect(SESSION_KIND_META.ps.badgeClass).not.toBe(SESSION_KIND_META.lab.badgeClass);
    expect(SESSION_KIND_META.ps.cellClass).not.toBe(SESSION_KIND_META.lab.cellClass);
  });

  it("normalizes exact rooms without fabricating placeholders", () => {
    expect(normalizeRoomName("NH 103")).toBe("NH 103");
    expect(normalizeRoomName("  HD 301 ")).toBe("HD 301");
    expect(normalizeRoomName("N/A")).toBeNull();
    expect(normalizeRoomName("TBA")).toBeNull();
    expect(normalizeRoomName("")).toBeNull();
    expect(formatRoomDisplay(null)).toBe("TBA");
    expect(formatRoomDisplay("BM B4")).toBe("BM B4");
  });
});

describe("MIS 251 Exact Per-Slot Room & Session Preservation (Zero Bleed)", () => {
  const mis251 = {
    id: 53187,
    course_code: "MIS 251",
    section: "01",
    title: "INFORMATION TECHNOLOGY INFRASTRUCTURES",
    term_id: "2026/2027-1",
    instructor: "BİLGİN METİN",
    slots: [
      { day_code: "T", slot_hour: 8, room_name: "NH 103", session_type: "class" as const, slot_order: 0 },
      { day_code: "Th", slot_hour: 7, room_name: "HD 301", session_type: "class" as const, slot_order: 1 },
      { day_code: "Th", slot_hour: 8, room_name: "HD 301", session_type: "class" as const, slot_order: 2 },
      { day_code: "T", slot_hour: 7, room_name: "BM B4", session_type: "ps" as const, slot_order: 3 }
    ]
  };

  it("preserves exact rooms NH 103, HD 301, HD 301 (Class) and BM B4 (P.S.) in timetable matrix", () => {
    const matrix = buildScheduleMatrix([mis251]);

    const t7 = matrix.get("T_7");
    const t8 = matrix.get("T_8");
    const th7 = matrix.get("Th_7");
    const th8 = matrix.get("Th_8");

    expect(t7).toHaveLength(1);
    expect(t7![0].session_kind).toBe("ps");
    expect(t7![0].room_name).toBe("BM B4");
    expect(t7![0].campus).toBe("Kuzey");

    expect(t8).toHaveLength(1);
    expect(t8![0].session_kind).toBe("class");
    expect(t8![0].room_name).toBe("NH 103");
    expect(t8![0].campus).toBe("Kuzey");

    expect(th7).toHaveLength(1);
    expect(th7![0].session_kind).toBe("class");
    expect(th7![0].room_name).toBe("HD 301");
    expect(th7![0].campus).toBe("Hisar");

    expect(th8).toHaveLength(1);
    expect(th8![0].session_kind).toBe("class");
    expect(th8![0].room_name).toBe("HD 301");
    expect(th8![0].campus).toBe("Hisar");
  });

  it("never forward-fills rooms across contiguous T 7 (P.S.) and T 8 (Class) or missing Class hours", () => {
    const courseWithMissingRooms = {
      id: 999,
      course_code: "MIS 251",
      section: "01",
      title: "INFORMATION TECHNOLOGY INFRASTRUCTURES",
      slots: [
        { day_code: "T", slot_hour: 7, room_name: "BM B4", session_type: "ps" as const, slot_title: "P.S." },
        { day_code: "T", slot_hour: 8, room_name: null, session_type: "class" as const, slot_title: null },
        { day_code: "T", slot_hour: 9, room_name: "N/A", session_type: "class" as const, slot_title: null }
      ]
    };

    const matrix = buildScheduleMatrix([courseWithMissingRooms]);
    expect(matrix.get("T_7")![0].room_name).toBe("BM B4");
    expect(matrix.get("T_8")![0].room_name).toBeNull();
    expect(matrix.get("T_9")![0].room_name).toBeNull();

    // Also verify reverse direction: Class with NH 103 followed by P.S. with missing room
    const reverse = {
      id: 1000,
      course_code: "MIS 251",
      section: "02",
      title: "INFORMATION TECHNOLOGY INFRASTRUCTURES",
      slots: [
        { day_code: "M", slot_hour: 1, room_name: "NH 103", session_type: "class" as const },
        { day_code: "M", slot_hour: 2, room_name: "", session_type: "ps" as const, slot_title: "P.S." },
        { day_code: "M", slot_hour: 3, room_name: null, session_type: "class" as const }
      ]
    };
    const revMatrix = buildScheduleMatrix([reverse]);
    expect(revMatrix.get("M_1")![0].room_name).toBe("NH 103");
    expect(revMatrix.get("M_2")![0].room_name).toBeNull();
    expect(revMatrix.get("M_3")![0].room_name).toBeNull();
  });

  it("distinguishes disabled-slot keys across session kind and room at the same day/hour", () => {
    const psA = buildDisabledSlotKey({ day_code: "T", slot_hour: 7, session_type: "ps", room_name: "BM B4" });
    const psB = buildDisabledSlotKey({ day_code: "T", slot_hour: 7, session_type: "ps", room_name: "NH 103" });
    const clsA = buildDisabledSlotKey({ day_code: "T", slot_hour: 7, session_type: "class", room_name: "BM B4" });

    expect(psA).not.toBe(psB);
    expect(psA).not.toBe(clsA);
    expect(psB).not.toBe(clsA);
  });

  it("sorts slots deterministically by slot_order or canonical class -> ps -> lab order", () => {
    const unordered = [
      { day_code: "T", slot_hour: 7, session_type: "ps" as const, room_name: "BM B4" },
      { day_code: "F", slot_hour: 3, session_type: "lab" as const, room_name: "KB 101" },
      { day_code: "T", slot_hour: 8, session_type: "class" as const, room_name: "NH 103" }
    ];
    const sorted = sortSlotsCanonically(unordered);
    expect(sorted.map((s) => s.session_type)).toEqual(["class", "ps", "lab"]);
  });

  it("generates unique commuteRisk keys when comparing two sections of the same course", () => {
    const courses = [
      {
        id: 1,
        course_code: "MATH 101",
        section: "01",
        slots: [{ day_code: "M", slot_hour: 1, room_name: "NH 103", session_type: "class" as const }]
      },
      {
        id: 2,
        course_code: "MATH 101",
        section: "02",
        slots: [{ day_code: "M", slot_hour: 1, room_name: "NH 105", session_type: "class" as const }]
      },
      {
        id: 3,
        course_code: "MIS 251",
        section: "01",
        slots: [{ day_code: "M", slot_hour: 2, room_name: "HD 301", session_type: "class" as const }]
      }
    ];

    const matrix = buildScheduleMatrix(courses);
    const risks = computeCommuteRisks(matrix);
    expect(risks).toHaveLength(2);
    expect(risks[0].campusFrom).toBe("Kuzey");
    expect(risks[0].campusTo).toBe("Hisar");

    const keys = risks.map((r, i) => commuteRiskKey(r, i));
    expect(new Set(keys).size).toBe(keys.length);
  });

  it("includes [P.S.] / [Lab] tags, Session line, term-scoped UID, and exact per-slot rooms in .ics", () => {
    const icsFall = generateICS([mis251], "MIS 251 Fall");
    const icsSpring = generateICS([{ ...mis251, term_id: "2026/2027-2" }], "MIS 251 Spring");

    expect(icsFall).toContain("SUMMARY:MIS 251.01 [P.S.] - INFORMATION TECHNOLOGY INFRASTRUCTURES\r\n");
    expect(icsFall).toContain("SUMMARY:MIS 251.01 - INFORMATION TECHNOLOGY INFRASTRUCTURES\r\n");
    expect(icsFall).toContain("Session: P.S.\\n");
    expect(icsFall).toContain("Session: Class\\n");
    expect(icsFall).toContain("LOCATION:NH 103\r\n");
    expect(icsFall).toContain("LOCATION:HD 301\r\n");
    expect(icsFall).toContain("LOCATION:BM B4\r\n");
    expect(icsFall).toContain("UID:2026-2027-1-MIS-251.01-ps-T-7-3@bountools.com\r\n");
    expect(icsSpring).toContain("UID:2026-2027-2-MIS-251.01-ps-T-7-3@bountools.com\r\n");
  });

  it("emits typed session name in Schema.org JSON-LD courseSchedule", () => {
    const history: CourseHistoryItem[] = [
      {
        id: 53187,
        term_id: "2026/2027-1",
        section: "01",
        title: "INFORMATION TECHNOLOGY INFRASTRUCTURES",
        slots: [
          { day: "T", hour: 8, room: "NH 103", session_type: "class", slot_order: 0 },
          { day: "Th", hour: 7, room: "HD 301", session_type: "class", slot_order: 1 },
          { day: "T", hour: 7, room: "BM B4", title: "P.S.", session_type: "ps", slot_order: 2 }
        ]
      }
    ];

    const jsonLd: any = generateCourseJsonLd("MIS 251", history, history[0]);
    const course = (jsonLd["@graph"] as any[]).find((x) => x["@type"] === "Course");
    const schedule = course.hasCourseInstance[0].courseSchedule;
    expect(schedule).toHaveLength(3);
    expect(schedule[0].name).toBe("Class");
    expect(schedule[0].location.name).toBe("NH 103");
    expect(schedule[1].location.name).toBe("HD 301");
    expect(schedule[2].name).toBe("P.S.");
    expect(schedule[2].location.name).toBe("BM B4");
  });

  it("preserves backward compatibility and typed session_type/slot_order in localStorage planner schema", () => {
    const raw = JSON.stringify([
      {
        id: 53187,
        course_code: "MIS 251",
        section: "01",
        title: "INFORMATION TECHNOLOGY INFRASTRUCTURES",
        slots: [
          { day_code: "T", slot_hour: 8, room_name: "NH 103", slot_title: "INFORMATION TECHNOLOGY INFRASTRUCTURES" },
          { day_code: "T", slot_hour: 7, room_name: "BM B4", slot_title: "P.S." },
          { day_code: "Th", slot_hour: 7, room_name: "HD 301", session_type: "class", slot_order: 1 }
        ]
      },
      {
        id: 1001,
        course_code: "PSY 101",
        section: "01",
        title: "INTRODUCTION TO PSYCHOLOGY",
        slots: [
          { day_code: "M", slot_hour: 2, room_name: "TB 130", slot_title: "INTRODUCTION TO PSYCHOLOGY" }
        ]
      }
    ]);

    const parsed = safeParsePlannerCourses(raw);
    expect(parsed).toHaveLength(2);
    expect(parsed[0].slots[0].session_type).toBe("class");
    expect(parsed[0].slots[1].session_type).toBe("ps");
    expect(parsed[0].slots[2].session_type).toBe("class");
    expect(parsed[0].slots[2].slot_order).toBe(1);
    expect(parsed[1].slots[0].session_type).toBe("class");

    const norm = normalizeSlot(parsed[0].slots[1], 1, parsed[0].title);
    expect(norm?.kind).toBe("ps");
    expect(norm?.room).toBe("BM B4");
  });

  it("preserves SearchCourseHit payloads with string room fields across localStorage save and reload", () => {
    // Mirrors Meilisearch (_build_meili_document) & PG fallback (_serialize_db_search_hit) payloads
    const searchHitSaved = JSON.stringify([
      {
        id: 53187,
        course_code: "MIS 251",
        section: "01",
        title: "INFORMATION TECHNOLOGY INFRASTRUCTURES",
        term: "2026/2027-1",
        instructor: "BİLGİN METİN",
        credits: 3,
        ects: 6,
        slots: [
          { day_code: "T", slot_hour: 8, room: "NH 103", room_name: "NH 103", session_type: "class", slot_order: 0 },
          { day_code: "Th", slot_hour: 7, room: "HD 301", session_type: "class", slot_order: 1 },
          { day_code: "Th", slot_hour: 8, room: "HD 301", room_name: "HD 301", session_type: "class", slot_order: 2 },
          { day_code: "T", slot_hour: 7, room: "BM B4", room_name: "BM B4", slot_title: "P.S.", session_type: "ps", slot_order: 3 }
        ]
      }
    ]);

    const firstReload = safeParsePlannerCourses(searchHitSaved);
    expect(firstReload).toHaveLength(1);
    expect(firstReload[0].slots).toHaveLength(4);
    expect(firstReload[0].slots.map((s) => [s.day_code, s.slot_hour, s.room_name, s.session_type])).toEqual([
      ["T", 8, "NH 103", "class"],
      ["Th", 7, "HD 301", "class"],
      ["Th", 8, "HD 301", "class"],
      ["T", 7, "BM B4", "ps"]
    ]);
    // Raw string `room` is normalized out so re-serialization stays clean
    expect(firstReload[0].slots[0].room).toBeNull();

    // Round-trip save -> reload
    const secondReload = safeParsePlannerCourses(JSON.stringify(firstReload));
    expect(secondReload).toHaveLength(1);
    const matrix = buildScheduleMatrix(secondReload);
    expect(matrix.get("T_8")![0].room_name).toBe("NH 103");
    expect(matrix.get("Th_7")![0].room_name).toBe("HD 301");
    expect(matrix.get("T_7")![0].room_name).toBe("BM B4");
    expect(matrix.get("T_7")![0].session_kind).toBe("ps");
  });
});

describe("Quota Presentation, UTC Freshness, Course Code Normalization & SSR URL Rewriting", () => {
  it("renders is_unlimited quotas as sky/Unlimited with ∞ instead of red Full / 0", () => {
    const unlimitedNull = formatQuotaPresentation({
      status: null,
      available: null,
      is_consent: false,
      is_unlimited: true
    });
    expect(unlimitedNull.badgeTone).toBe("sky");
    expect(unlimitedNull.badgeText).toBe("Unlimited");
    expect(unlimitedNull.availableText).toBe("∞");

    const unlimitedMarkedFull = formatQuotaPresentation({
      status: "Full",
      available: 0,
      is_consent: false,
      is_unlimited: true
    });
    expect(unlimitedMarkedFull.badgeTone).toBe("sky");
    expect(unlimitedMarkedFull.badgeText).toBe("Unlimited");
    expect(unlimitedMarkedFull.availableText).toBe("∞");

    const unlimitedOpen = formatQuotaPresentation({
      status: "Open",
      available: null,
      is_consent: false,
      is_unlimited: true
    });
    expect(unlimitedOpen.badgeTone).toBe("sky");
    expect(unlimitedOpen.badgeText).toBe("Open");
    expect(unlimitedOpen.availableText).toBe("∞");
  });

  it("renders consent-required quotas with null available as amber Consent / — instead of 0", () => {
    const consent = formatQuotaPresentation({
      status: null,
      available: null,
      is_consent: true,
      is_unlimited: false
    });
    expect(consent.badgeTone).toBe("amber");
    expect(consent.badgeText).toBe("Consent");
    expect(consent.availableText).toBe("—");
    expect(consent.availableTone).toBe("amber");

    const standardFull = formatQuotaPresentation({
      status: "Full",
      available: 0,
      is_consent: false,
      is_unlimited: false
    });
    expect(standardFull.badgeTone).toBe("rose");
    expect(standardFull.availableText).toBe("0");
  });

  it("parses T-naive and space-separated ISO timestamps as UTC without local TZ drift", () => {
    const naiveT = parseUtcTimestamp("2026-12-10T10:00:00");
    const naiveMicro = parseUtcTimestamp("2026-12-10T10:00:00.123456");
    const naiveSpace = parseUtcTimestamp("2026-12-10 10:00:00");
    const explicitOffset = parseUtcTimestamp("2026-12-10T13:00:00+03:00");
    const explicitZ = parseUtcTimestamp("2026-12-10T10:00:00Z");

    expect(naiveT?.toISOString()).toBe("2026-12-10T10:00:00.000Z");
    expect(naiveMicro?.toISOString()).toBe("2026-12-10T10:00:00.123Z");
    expect(naiveSpace?.toISOString()).toBe("2026-12-10T10:00:00.000Z");
    expect(explicitOffset?.toISOString()).toBe("2026-12-10T10:00:00.000Z");
    expect(explicitZ?.toISOString()).toBe("2026-12-10T10:00:00.000Z");
    expect(parseUtcTimestamp("not-a-date")).toBeNull();
  });

  it("computes explicit loading/offline/degraded freshness states accurately", () => {
    const now = new Date("2026-12-10T12:00:00.000Z");

    const checking = computeScrapeFreshness(null, "loading", now);
    expect(checking.text).toBe("Scraped: Checking...");
    expect(checking.statusClass).toBe("slate");

    const offline = computeScrapeFreshness(null, "error", now);
    expect(offline.text).toBe("Scraped: Offline");
    expect(offline.statusClass).toBe("rose");

    const fresh = computeScrapeFreshness(
      {
        status: "healthy",
        last_scraped_at: "2026-12-10T10:00:00",
        is_stale: false
      },
      "ready",
      now
    );
    expect(fresh.text).toBe("Scraped 2h ago");
    expect(fresh.statusClass).toBe("emerald");

    const degradedFailed = computeScrapeFreshness(
      {
        status: "degraded",
        last_scraped_at: "2026-12-10T11:30:00",
        is_stale: true,
        upstream_run: { status: "failed", error_message: "403 Forbidden" }
      },
      "ready",
      now
    );
    expect(degradedFailed.text).toBe("Scraped 30m ago (Degraded)");
    expect(degradedFailed.statusClass).toBe("rose");
    expect(degradedFailed.tooltip).toContain("403 Forbidden");

    const degradedPartial = computeScrapeFreshness(
      {
        status: "degraded",
        last_scraped_at: "2026-12-10T11:30:00",
        is_stale: true,
        upstream_run: { status: "partial" }
      },
      "ready",
      now
    );
    expect(degradedPartial.statusClass).toBe("amber");
  });

  it("normalizes course code chips consistently across compact and spaced inputs", () => {
    expect(normalizeCourseCodeChip("cmpe150")).toBe("CMPE 150");
    expect(normalizeCourseCodeChip("  CMPE   150 ")).toBe("CMPE 150");
    expect(normalizeCourseCodeChip("cmpe48a")).toBe("CMPE 48A");
    expect(normalizeCourseCodeList("cmpe150, CMPE 150, hist105, HIST  105")).toEqual([
      "CMPE 150",
      "HIST 105"
    ]);
  });

  it("resolves SSR API_BASE to /api for loopback/base-matching PUBLIC_API_URL and rewrites handleFetch requests", async () => {
    const { resolveApiBaseFromEnv, rewriteSsrApiUrl } = await import("../src/lib/config");
    const { handleFetch } = await import("../src/hooks.server");

    expect(
      resolveApiBaseFromEnv({
        isBrowser: false,
        publicApiUrl: "http://localhost/api",
        publicBaseUrl: "https://bountools.com"
      })
    ).toBe("/api");

    expect(
      resolveApiBaseFromEnv({
        isBrowser: false,
        publicApiUrl: "https://bountools.com/api",
        publicBaseUrl: "https://bountools.com"
      })
    ).toBe("/api");

    expect(
      resolveApiBaseFromEnv({
        isBrowser: true,
        publicApiUrl: "http://localhost/api",
        browserHostname: "bountools.com"
      })
    ).toBe("/api");

    expect(
      rewriteSsrApiUrl({
        requestUrl: "http://localhost/api/v1/courses/history/CMPE%20150?x=1",
        eventOrigin: "https://bountools.com",
        internalApiUrl: "http://backend:8000",
        publicApiUrl: "http://localhost/api",
        publicBaseUrl: "https://bountools.com"
      })
    ).toBe("http://backend:8000/v1/courses/history/CMPE%20150?x=1");

    expect(
      rewriteSsrApiUrl({
        requestUrl: "https://bountools.com/api/v1/system/status",
        eventOrigin: "http://localhost:3000",
        internalApiUrl: "http://backend:8000",
        publicApiUrl: "https://bountools.com/api",
        publicBaseUrl: "https://bountools.com"
      })
    ).toBe("http://backend:8000/v1/system/status");

    expect(
      rewriteSsrApiUrl({
        requestUrl: "https://umami.bogazici.app/script.js",
        eventOrigin: "https://bountools.com",
        internalApiUrl: "http://backend:8000",
        publicApiUrl: "http://localhost/api",
        publicBaseUrl: "https://bountools.com"
      })
    ).toBeNull();

    let capturedUrl = "";
    await handleFetch({
      event: { url: new URL("https://bountools.com/course/CMPE%20150") } as any,
      request: new Request("http://127.0.0.1/api/v1/courses/history/CMPE%20150"),
      fetch: (async (input: RequestInfo | URL) => {
        capturedUrl = input instanceof Request ? input.url : String(input);
        return new Response("[]", { status: 200 });
      }) as typeof fetch
    });
    expect(capturedUrl).toBe("http://backend:8000/v1/courses/history/CMPE%20150");
  });
});

describe("Default Term Rollover, OBIKAS URL Sanitization & Timestamp Formatting", () => {
  it("avoids future stub terms and selects the current active term when it has data", () => {
    const terms: Term[] = [
      { id: "2026/2027-3", academic_year: "2026/2027", semester_num: 3, is_current: false, has_schedule_slots: true, has_assigned_rooms: true },
      { id: "2026/2027-2", academic_year: "2026/2027", semester_num: 2, is_current: false, has_schedule_slots: false, has_assigned_rooms: false },
      { id: "2026/2027-1", academic_year: "2026/2027", semester_num: 1, is_current: true, has_schedule_slots: true, has_assigned_rooms: true }
    ];

    expect(selectDefaultTerm(terms, "schedule")).toBe("2026/2027-1");
    expect(selectDefaultTerm(terms, "rooms")).toBe("2026/2027-1");
  });

  it("rolls back to the most recent populated term when is_current rolls to an empty 0-slot term", () => {
    const terms: Term[] = [
      { id: "2026/2027-3", academic_year: "2026/2027", semester_num: 3, is_current: false, has_schedule_slots: true, has_assigned_rooms: true },
      { id: "2026/2027-2", academic_year: "2026/2027", semester_num: 2, is_current: true, has_schedule_slots: false, has_assigned_rooms: false },
      { id: "2026/2027-1", academic_year: "2026/2027", semester_num: 1, is_current: false, has_schedule_slots: true, has_assigned_rooms: true }
    ];

    expect(selectDefaultTerm(terms, "schedule")).toBe("2026/2027-1");
    expect(selectDefaultTerm(terms, "rooms")).toBe("2026/2027-1");
  });

  it("distinguishes has_schedule_slots from has_assigned_rooms between Weekly Planner and Classroom Matrix", () => {
    const terms: Term[] = [
      { id: "2026/2027-2", academic_year: "2026/2027", semester_num: 2, is_current: true, has_schedule_slots: true, has_assigned_rooms: false },
      { id: "2026/2027-1", academic_year: "2026/2027", semester_num: 1, is_current: false, has_schedule_slots: true, has_assigned_rooms: true }
    ];

    expect(selectDefaultTerm(terms, "schedule")).toBe("2026/2027-2");
    expect(selectDefaultTerm(terms, "rooms")).toBe("2026/2027-1");
  });

  it("handles legacy terms without availability flags, all-empty fallback, and empty arrays", () => {
    const legacyTerms: Term[] = [
      { id: "2026/2027-3", academic_year: "2026/2027", semester_num: 3 },
      { id: "2026/2027-1", academic_year: "2026/2027", semester_num: 1, is_current: true }
    ];
    expect(selectDefaultTerm(legacyTerms, "schedule")).toBe("2026/2027-1");
    expect(selectDefaultTerm(legacyTerms, "rooms")).toBe("2026/2027-1");

    const allEmpty: Term[] = [
      { id: "2026/2027-3", academic_year: "2026/2027", semester_num: 3, is_current: false, has_schedule_slots: false, has_assigned_rooms: false },
      { id: "2026/2027-2", academic_year: "2026/2027", semester_num: 2, is_current: true, has_schedule_slots: false, has_assigned_rooms: false }
    ];
    expect(selectDefaultTerm(allEmpty, "schedule")).toBe("2026/2027-2");
    expect(selectDefaultTerm(allEmpty, "rooms")).toBe("2026/2027-2");

    const noCurrent: Term[] = [
      { id: "2026/2027-2", academic_year: "2026/2027", semester_num: 2, has_schedule_slots: false },
      { id: "2026/2027-1", academic_year: "2026/2027", semester_num: 1, has_schedule_slots: true }
    ];
    expect(selectDefaultTerm(noCurrent, "schedule")).toBe("2026/2027-1");
    expect(selectDefaultTerm([], "schedule")).toBe("");
  });

  it("matches explicit ?term= requests across slash and hyphen variants", () => {
    const terms: Term[] = [
      { id: "2026/2027-2", academic_year: "2026/2027", semester_num: 2 },
      { id: "2026/2027-1", academic_year: "2026/2027", semester_num: 1 }
    ];
    expect(matchRequestedTerm(terms, "2026/2027-1")).toBe("2026/2027-1");
    expect(matchRequestedTerm(terms, " 2026-2027-1 ")).toBe("2026/2027-1");
    expect(matchRequestedTerm(terms, "2020/2021-1")).toBeNull();
    expect(matchRequestedTerm(terms, null)).toBeNull();
  });

  it("repairs corrupted OBIKAS section query tokens and blocks unsafe URL protocols", () => {
    expect(
      sanitizeObikasUrl("https://registration.bogazici.edu.tr/scripts/coursedescription.asp?course=CMPE150§ion=01")
    ).toBe("https://registration.bogazici.edu.tr/scripts/coursedescription.asp?course=CMPE150&section=01");

    expect(
      sanitizeObikasUrl("https://registration.bogazici.edu.tr/scripts/coursedescription.asp?course=CMPE150%C2%A7ion=02")
    ).toBe("https://registration.bogazici.edu.tr/scripts/coursedescription.asp?course=CMPE150&section=02");

    expect(
      sanitizeObikasUrl("https://registration.bogazici.edu.tr/scripts/coursedescription.asp?course=CMPE150%c2%a7ion=03")
    ).toBe("https://registration.bogazici.edu.tr/scripts/coursedescription.asp?course=CMPE150&section=03");

    expect(
      sanitizeObikasUrl("https://registration.bogazici.edu.tr/scripts/coursedescription.asp?course=CMPE150%A7ion=04")
    ).toBe("https://registration.bogazici.edu.tr/scripts/coursedescription.asp?course=CMPE150&section=04");

    expect(sanitizeObikasUrl("javascript:alert(1)")).toBeNull();
    expect(sanitizeObikasUrl("data:text/html,<script>alert(1)</script>")).toBeNull();
    expect(sanitizeObikasUrl("not-a-url")).toBeNull();
    expect(sanitizeObikasUrl(null)).toBeNull();
  });

  it("formats microsecond ISO and UTC timestamps into deterministic human-readable labels", () => {
    expect(formatUtcTimestamp("2026-12-10T13:00:17.344983+00:00")).toBe("Dec 10, 2026, 13:00 UTC");
    expect(formatUtcTimestamp("2026-12-10T16:00:00+03:00")).toBe("Dec 10, 2026, 13:00 UTC");
    expect(formatUtcTimestamp("2026-12-10 09:05:12")).toBe("Dec 10, 2026, 09:05 UTC");
    expect(formatUtcTimestamp("unparseable-raw")).toBe("unparseable-raw");
    expect(formatUtcTimestamp(null)).toBe("");
  });
});

describe("Turkish/ASCII Search Folding, Token Matching & Strict Table Sorting", () => {
  it("aligns foldAscii with backend NFKD, combining marks, German ß, ZWSP, and trim-after-strip rules", () => {
    expect(foldAscii("NAZIM ZİYA PERDAHÇI")).toBe("nazim ziya perdahci");
    expect(foldAscii("Nazım Ziya Perdahçı")).toBe("nazim ziya perdahci");
    expect(foldAscii("Lab²")).toBe("lab2");
    expect(foldAscii("Weiß")).toBe("weiss");
    expect(foldAscii("\u0301 hello")).toBe("hello");
    expect(foldAscii("x\u1ab0y")).toBe("xy");
    expect(foldAscii("CMPE\u200B150\uFEFF")).toBe("cmpe150");
  });

  it("matches multi-token Turkish/ASCII queries while rejecting single-char floor false positives and nullish coercion", () => {
    expect(matchesFoldedQuery("BİM 2LAB Bilgi İşlem Merkezi", "bilgi islem")).toBe(true);
    expect(matchesFoldedQuery("MSG TURİZM VE OTEL İŞLETMECİLİĞİ PROGRAMI", "turizm isletme")).toBe(true);
    expect(matchesFoldedQuery("KB 210 Kare Blok", "KB 1")).toBe(false);
    expect(matchesFoldedQuery("KB 101 Kare Blok", "KB 1")).toBe(true);
    expect(matchesFoldedQuery("NH 301 New Hall", "NH 1")).toBe(false);
    expect(matchesFoldedFields([null, undefined, "CMPE 150", "Introduction to Computing"], compileFoldedQuery("null"))).toBe(false);
    expect(matchesFoldedFields(["CMPE 150", "Introduction to Computing", "2025/2026-1"], compileFoldedQuery("cmpe computing 2025"))).toBe(true);
  });

  it("preserves strict weak ordering for NaN/null/mixed values and proper English vs Turkish locale collation", () => {
    const nums = [10, Number.NaN, 2, undefined, 5, null, 0, 1];
    nums.sort((a, b) => compareSortValues(a, b, "asc", "en"));
    expect(nums.slice(0, 5)).toEqual([0, 1, 2, 5, 10]);

    // Mixed-case English titles must not invert I/i under Turkish dotless-I collation
    expect(compareSortValues("MICROECONOMICS", "Microbiology", "asc", "en")).toBeGreaterThan(0);
    expect(compareSortValues("HISTORY", "High", "asc", "en")).toBeGreaterThan(0);

    // Turkish names sort Ç/İ/Ö before Z
    const trNames = ["Zeynep", "Çağrı", "İsmail", "Özlem", "Ahmet"];
    trNames.sort(compareLocaleTr);
    expect(trNames).toEqual(["Ahmet", "Çağrı", "İsmail", "Özlem", "Zeynep"]);
  });
});
