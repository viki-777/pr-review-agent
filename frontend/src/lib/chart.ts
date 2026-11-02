// Strip-chart math shared by all three levels of the dashboard. Pure functions
// only — the actual drawing lives in StripChart.tsx as authored SVG/CSS.

const HOUR = 3_600_000;
const DAY = 24 * HOUR;
const MIN_SPAN_MS = 2 * HOUR; // floor so a single-point lane still reads as a timeline

export type Severity = "CRITICAL" | "HIGH" | "MEDIUM" | "LOW" | "INFO" | null;

/** Ink weight (stroke width, px) — the tick's line thickness encodes highest severity. */
export function severityWeight(severity: Severity): number {
  switch (severity) {
    case "CRITICAL":
      return 4.5;
    case "HIGH":
      return 3.25;
    case "MEDIUM":
      return 2.25;
    case "LOW":
      return 1.5;
    case "INFO":
      return 1.25;
    default:
      return 1; // no findings recorded
  }
}

export type Domain = { start: number; end: number };

/**
 * Domain always ends at "now" — every lane, at every level, is the same
 * recorder read at the same instant. Start is the earliest mark in THIS
 * lane's own data, which is what makes project/PR views read as the same
 * instrument at finer resolution: fewer, more recent marks, same grammar.
 */
export function computeDomain(times: number[], nowMs: number): Domain {
  const earliest = times.length > 0 ? Math.min(...times) : nowMs - MIN_SPAN_MS;
  const start = Math.min(earliest, nowMs - MIN_SPAN_MS);
  const span = nowMs - start;
  const pad = Math.max(span * 0.06, 30 * 60_000);
  return { start: start - pad, end: nowMs };
}

/** Position of a timestamp within a domain, as a 0–100 percent. */
export function pct(t: number, domain: Domain): number {
  const span = domain.end - domain.start;
  if (span <= 0) return 100;
  return Math.min(100, Math.max(0, ((t - domain.start) / span) * 100));
}

/** Major/minor grid spacing (as % of domain width) — adapts to how wide the domain is. */
export function gridPercents(domain: Domain): { majorPct: number; minorPct: number } {
  const span = domain.end - domain.start;
  let majorMs: number;
  let minorMs: number;
  if (span <= 6 * HOUR) {
    majorMs = HOUR;
    minorMs = 15 * 60_000;
  } else if (span <= 2 * DAY) {
    majorMs = 6 * HOUR;
    minorMs = HOUR;
  } else if (span <= 14 * DAY) {
    majorMs = DAY;
    minorMs = 6 * HOUR;
  } else if (span <= 60 * DAY) {
    majorMs = 7 * DAY;
    minorMs = DAY;
  } else {
    majorMs = 30 * DAY;
    minorMs = 7 * DAY;
  }
  return { majorPct: (majorMs / span) * 100, minorPct: (minorMs / span) * 100 };
}

export function formatTimestamp(t: number): string {
  return new Date(t)
    .toLocaleString("en-US", {
      month: "short",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    })
    .replace(",", "");
}
