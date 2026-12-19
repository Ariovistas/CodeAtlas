// Small hand-drawn SVG charts: no chart library, so the bundle stays small and the CSP stays strict.

export interface Series { name: string; color: string }
export interface Group { label: string; values: (number | null)[]; ci?: ([number, number] | null)[] }

export function GroupedBars({ groups, series, max = 1, height = 240, format = (v: number) => v.toFixed(2) }: {
  groups: Group[]; series: Series[]; max?: number; height?: number; format?: (v: number) => string;
}) {
  const left = 36, bottom = 54, top = 14;
  const groupW = Math.max(70, series.length * 26 + 22);
  const width = left + groups.length * groupW + 10;
  const plotH = height - bottom - top;
  const y = (v: number) => top + plotH - (Math.min(v, max) / max) * plotH;
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((t) => t * max);
  return (
    <div className="chart">
      <svg viewBox={`0 0 ${width} ${height}`} width="100%" style={{ maxWidth: width }} role="img" aria-label="bar chart">
        {ticks.map((t) => (
          <g key={t}>
            <line x1={left} x2={width - 6} y1={y(t)} y2={y(t)} className="grid" />
            <text x={left - 6} y={y(t) + 4} textAnchor="end" className="axis">{t.toFixed(2)}</text>
          </g>
        ))}
        {groups.map((g, gi) => {
          const x0 = left + gi * groupW + 12;
          return (
            <g key={g.label}>
              {g.values.map((v, si) => {
                if (v === null) return null;
                const bx = x0 + si * 26;
                const ci = g.ci?.[si];
                return (
                  <g key={si}>
                    <rect x={bx} y={y(v)} width={20} height={top + plotH - y(v)} rx={3} fill={series[si].color}>
                      <title>{`${g.label} · ${series[si].name}: ${format(v)}${ci ? ` (95% CI ${ci[0].toFixed(2)}–${ci[1].toFixed(2)})` : ""}`}</title>
                    </rect>
                    {ci && <line x1={bx + 10} x2={bx + 10} y1={y(ci[0])} y2={y(ci[1])} className="ci" />}
                  </g>
                );
              })}
              <text x={x0 + (series.length * 26) / 2 - 3} y={height - bottom + 16} textAnchor="middle" className="axis xlabel">
                {g.label.split("+").map((part, i) => <tspan key={i} x={x0 + (series.length * 26) / 2 - 3} dy={i ? 12 : 0}>{(i ? "+" : "") + part}</tspan>)}
              </text>
            </g>
          );
        })}
      </svg>
      <div className="legend">
        {series.map((s) => <span key={s.name}><i style={{ background: s.color }} /> {s.name}</span>)}
      </div>
    </div>
  );
}

export function Meter({ value, label }: { value: number | null | undefined; label: string }) {
  const v = value ?? 0;
  return (
    <div className="meter">
      <div className="meter-top"><span>{label}</span><b>{value === null || value === undefined ? "—" : `${Math.round(v * 100)}%`}</b></div>
      <div className="bar"><div style={{ width: `${Math.round(v * 100)}%` }} /></div>
    </div>
  );
}
