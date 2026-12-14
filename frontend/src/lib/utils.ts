import { parseUtcTimestamp, type Term } from "./types";

const SHORT_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/**
 * Converts an array of objects into a CSV string and triggers a browser download.
 * @param data Array of objects to export
 * @param filename Name of the file (without extension)
 */
export function exportToCSV(data: Record<string, unknown>[], filename: string) {
  if (!data || data.length === 0) return;

  // Extract headers from the first object
  const headers = Object.keys(data[0]);
  
  // Create CSV rows
  const csvRows = [
    // Header row
    headers.map(h => `"${String(h).replace(/"/g, '""')}"`).join(','),
    // Data rows
    ...data.map(row => 
      headers.map(header => {
        let val = ('' + (row[header] ?? ''));
        // Neutralize CSV formula injection characters (including leading whitespace)
        if (/^\s*[=+\-@\t\r|]/.test(val)) {
          val = "'" + val;
        }
        const escaped = val.replace(/"/g, '""');
        return `"${escaped}"`;
      }).join(',')
    )
  ];

  const csvContent = csvRows.join('\n');
  const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  
  const link = document.createElement('a');
  link.setAttribute('href', url);
  link.setAttribute('download', `${filename}.csv`);
  link.style.visibility = 'hidden';
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/**
 * Maps Boğaziçi timetable slot numbers (1-14) to their standardized time intervals.
 * Slot 1: 09:00 - 10:00, ..., Slot 14: 22:00 - 23:00.
 */
export function formatSlotTime(hour: number | string | undefined | null): string {
  if (hour === undefined || hour === null) return "";
  const h = typeof hour === "string" ? parseInt(hour, 10) : hour;
  if (isNaN(h) || h < 1 || h > 14) return `Slot ${hour}`;
  const startHour = (8 + h).toString().padStart(2, "0");
  const endHour = (9 + h).toString().padStart(2, "0");
  return `${startHour}:00 - ${endHour}:00`;
}

const TERM_COLLATOR = new Intl.Collator("en", { numeric: true, sensitivity: "base" });

/**
 * Compares two term IDs in descending chronological order (newest first).
 * Normalizes `/` and `-` separators, compares numerically, and pins empty/missing terms last.
 */
export function compareTermIdsDesc(a?: string | null, b?: string | null): number {
  const cleanA = a?.trim() ?? "";
  const cleanB = b?.trim() ?? "";
  if (!cleanA && !cleanB) return 0;
  if (!cleanA) return 1;
  if (!cleanB) return -1;
  const normA = cleanA.replace(/\//g, "-");
  const normB = cleanB.replace(/\//g, "-");
  return TERM_COLLATOR.compare(normB, normA) || TERM_COLLATOR.compare(cleanB, cleanA);
}

/**
 * Matches a requested term string (allowing slash or hyphen separators) against term IDs.
 */
export function matchTermString(availableTerms: readonly string[], rawTerm?: string | null): string | null {
  const requested = rawTerm?.trim();
  if (!requested) return null;
  if (availableTerms.includes(requested)) return requested;
  const normalized = requested.replace(/\//g, "-");
  return availableTerms.find((id) => id.replace(/\//g, "-") === normalized) ?? null;
}

/**
 * Matches a requested term string (allowing slash or hyphen separators) against available terms.
 */
export function matchRequestedTerm(availableTerms: Term[], rawTerm?: string | null): string | null {
  return matchTermString(availableTerms.map((t) => t.id), rawTerm);
}

/**
 * Selects the best default term from a newest-first Term[] list.
 * Starts at the `is_current` term (or index 0 if none marked) and picks the first term
 * at-or-before current that satisfies the requested data availability flag, falling back
 * to the current term (or index 0) when none match.
 */
export function selectDefaultTerm(
  terms: Term[],
  requirement: "schedule" | "rooms" = "schedule"
): string {
  if (!terms || terms.length === 0) return "";
  const currentIdx = terms.findIndex((t) => t.is_current);
  const startIdx = currentIdx >= 0 ? currentIdx : 0;

  for (let i = startIdx; i < terms.length; i++) {
    const term = terms[i];
    const hasData =
      requirement === "rooms"
        ? term.has_assigned_rooms !== false
        : term.has_schedule_slots !== false;
    if (hasData) {
      return term.id;
    }
  }

  return terms[startIdx]?.id ?? terms[0].id;
}

/**
 * Formats an ISO/UTC timestamp (including microsecond precision) into a deterministic
 * human-readable UTC string (e.g., "Dec 10, 2026, 13:00 UTC").
 */
export function formatUtcTimestamp(ts?: string | null): string {
  if (!ts) return "";
  const date = parseUtcTimestamp(ts);
  if (!date) return ts.trim();
  const month = SHORT_MONTHS[date.getUTCMonth()];
  const day = date.getUTCDate();
  const year = date.getUTCFullYear();
  const hh = String(date.getUTCHours()).padStart(2, "0");
  const mm = String(date.getUTCMinutes()).padStart(2, "0");
  return `${month} ${day}, ${year}, ${hh}:${mm} UTC`;
}

/**
 * Validates an external http(s) URL and defensively repairs corrupted OBIKAS `&section=`
 * query parameters (`§ion=`, `%C2%A7ion=`, `%A7ion=` -> `&section=`).
 */
export function sanitizeObikasUrl(raw?: string | null): string | null {
  if (!raw) return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const repaired = trimmed.replace(/(?:\u00a7|%c2%a7|%a7)ion=/gi, "&section=");
  try {
    const parsed = new URL(repaired);
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.toString() : null;
  } catch {
    return null;
  }
}

const ZERO_WIDTH_RE = /[\u200B-\u200D\uFEFF]/g;
const TR_COLLATOR = new Intl.Collator("tr", { sensitivity: "base", numeric: true });
const EN_COLLATOR = new Intl.Collator("en", { sensitivity: "base", numeric: true });

/**
 * Folds Turkish and Latin diacritics into normalized lowercase ASCII for search matching.
 * Matches backend `fold_turkish_ascii` (NFKD, all Unicode Mn combining marks, ß -> ss, ZWSP stripped).
 */
export function foldAscii(raw: string | null | undefined): string {
  if (!raw) return "";
  return raw
    .replace(ZERO_WIDTH_RE, "")
    .replace(/[İIı]/g, "i")
    .replace(/[Şş]/g, "s")
    .replace(/[Ğğ]/g, "g")
    .replace(/[Üü]/g, "u")
    .replace(/[Öö]/g, "o")
    .replace(/[Çç]/g, "c")
    .replace(/[ßẞ]/g, "ss")
    .normalize("NFKD")
    .replace(/\p{Mn}/gu, "")
    .toLowerCase()
    .replace(/\s+/g, " ")
    .trim();
}

/**
 * Pre-compiles a search query once per keystroke into folded whitespace tokens.
 */
export function compileFoldedQuery(query: string | null | undefined): string[] {
  const folded = foldAscii(query);
  return folded ? folded.split(" ") : [];
}

/**
 * Matches pre-compiled query tokens against non-nullish string fields.
 * Single-character tokens require a word-prefix match (e.g. "KB 1" rejects "KB 210");
 * tokens of length >= 2 allow substring matches across folded fields.
 */
export function matchesFoldedFields(
  fields: ReadonlyArray<string | null | undefined>,
  tokens: readonly string[]
): boolean {
  if (tokens.length === 0) return true;
  const parts: string[] = [];
  for (const field of fields) {
    if (typeof field !== "string" || field.length === 0) continue;
    const folded = foldAscii(field);
    if (folded) parts.push(folded);
  }
  if (parts.length === 0) return false;
  const combined = parts.join(" ");
  const words = combined.split(" ");
  return tokens.every((tok) =>
    tok.length === 1
      ? words.some((w) => w.startsWith(tok))
      : combined.includes(tok)
  );
}

/**
 * Convenience wrapper matching a raw query against a single string after Turkish/ASCII folding.
 */
export function matchesFoldedQuery(
  haystack: string | null | undefined,
  query: string | null | undefined
): boolean {
  return matchesFoldedFields([haystack], compileFoldedQuery(query));
}

/**
 * Hoisted Turkish locale comparator with natural numeric ordering.
 */
export function compareLocaleTr(a: string | null | undefined, b: string | null | undefined): number {
  return TR_COLLATOR.compare(a ?? "", b ?? "");
}

function isMissingSortValue(val: unknown): boolean {
  if (val === null || val === undefined || val === "") return true;
  if (typeof val === "number") return !Number.isFinite(val);
  return false;
}

/**
 * Strict weak ordering comparator for mixed/nullable table cells.
 * Missing/non-finite values always sort last; finite numbers compare numerically;
 * strings compare via a hoisted Intl.Collator ("en" for English/code columns, "tr" for Turkish names).
 */
export function compareSortValues(
  valA: unknown,
  valB: unknown,
  dir: "asc" | "desc",
  locale: "tr" | "en" = "en"
): number {
  const missA = isMissingSortValue(valA);
  const missB = isMissingSortValue(valB);
  if (missA && missB) return 0;
  if (missA) return 1;
  if (missB) return -1;

  const mul = dir === "asc" ? 1 : -1;
  const numA = typeof valA === "number";
  const numB = typeof valB === "number";
  if (numA && numB) return (valA - valB) * mul;
  if (numA !== numB) return (numA ? -1 : 1) * mul;

  const collator = locale === "tr" ? TR_COLLATOR : EN_COLLATOR;
  return collator.compare(String(valA), String(valB)) * mul;
}
