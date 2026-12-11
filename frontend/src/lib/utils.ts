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

/**
 * Matches a requested term string (allowing slash or hyphen separators) against available terms.
 */
export function matchRequestedTerm(availableTerms: Term[], rawTerm?: string | null): string | null {
  const requested = rawTerm?.trim();
  if (!requested) return null;
  const exact = availableTerms.find((t) => t.id === requested);
  if (exact) return exact.id;
  const normalized = requested.replace(/\//g, "-");
  return availableTerms.find((t) => t.id.replace(/\//g, "-") === normalized)?.id ?? null;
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
