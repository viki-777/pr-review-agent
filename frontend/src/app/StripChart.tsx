import { computeDomain, formatTimestamp, gridPercents, pct, severityWeight, type Severity } from "@/lib/chart";

export type ChartMark = {
  key: string;
  time: number;
  confidence: number | null;
  severity: Severity;
  filled: boolean;
  href: string;
  label: string;
};

export type ChartLane = {
  key: string;
  label: string;
  sublabel?: string;
  marks: ChartMark[];
  emptyText?: string;
};

const PLOT_H = 72;
const MIN_TICK_H = 4;
const MAX_TICK_H = 54;

function tickHeight(confidence: number | null): number {
  if (confidence === null) return MIN_TICK_H;
  return MIN_TICK_H + Math.max(0, Math.min(1, confidence)) * (MAX_TICK_H - MIN_TICK_H);
}

/**
 * The strip chart. Every level of the dashboard (index, project, PR) renders
 * one of these — same grid, same trace ink, same now-line, different lanes.
 * Authored SVG per tick, CSS repeating-gradient for the grid. No chart lib.
 */
export default function StripChart({ lanes, now }: { lanes: ChartLane[]; now: number }) {
  return (
    <div className="chart">
      <div className="chart-head">
        <span className="mono">now &middot; {formatTimestamp(now)}</span>
      </div>
      <div className="lanes">
      {lanes.map((lane) => {
        const domain = computeDomain(
          lane.marks.map((m) => m.time),
          now
        );
        const { majorPct, minorPct } = gridPercents(domain);
        return (
          <div className="lane" key={lane.key}>
            <div className="lane-label">
              <div className="lane-name">{lane.label}</div>
              {lane.sublabel && <div className="lane-sub mono">{lane.sublabel}</div>}
            </div>
            <div
              className="lane-plot"
              style={
                {
                  "--major": `${majorPct}%`,
                  "--minor": `${minorPct}%`,
                } as React.CSSProperties
              }
            >
              {lane.marks.length === 0 && (
                <div className="lane-empty">{lane.emptyText ?? "No recordings yet"}</div>
              )}
              {lane.marks.map((m) => {
                const x = pct(m.time, domain);
                const h = tickHeight(m.confidence);
                const weight = severityWeight(m.severity);
                const cy = PLOT_H - h;
                return (
                  <a className="tick" key={m.key} href={m.href} style={{ left: `${x}%` }} aria-label={m.label}>
                    <svg width="14" height={PLOT_H} viewBox={`0 0 14 ${PLOT_H}`} aria-hidden="true">
                      <line x1="7" y1={PLOT_H} x2="7" y2={cy} className="tick-line" strokeWidth={weight} />
                      <circle cx="7" cy={cy} r="3.5" className={m.filled ? "tick-dot tick-dot-filled" : "tick-dot"} />
                    </svg>
                  </a>
                );
              })}
            </div>
          </div>
        );
      })}
      <div className="now-line" aria-hidden="true" />
      </div>
    </div>
  );
}
