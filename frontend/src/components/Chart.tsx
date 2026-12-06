/** Small hand-drawn charts (no chart library: it would triple the app's size). Each chart also
 * carries its numbers as text for screen readers. */

export interface Point {
  label: string;
  value: number;
}

/** Points scaled into a width × height box; a flat line sits at mid-height. */
export function scale(values: number[], width: number, height: number, pad = 4): [number, number][] {
  if (values.length === 0) return [];
  const low = Math.min(...values, 0);
  const high = Math.max(...values, 0);
  const span = high - low || 1;
  const step = values.length > 1 ? width / (values.length - 1) : 0;
  return values.map((v, i) => [
    Math.round(i * step * 10) / 10,
    Math.round((pad + (height - 2 * pad) * (1 - (v - low) / span)) * 10) / 10,
  ]);
}

function line(points: [number, number][]): string {
  return points.map(([x, y], i) => `${i ? "L" : "M"}${x} ${y}`).join(" ");
}

export function Sparkline(props: { values: number[]; color: string; label: string }) {
  const points = scale(props.values, 96, 30);
  if (points.length < 2) return null;
  return (
    <svg width="96" height="30" viewBox="0 0 96 30" role="img" aria-label={props.label}>
      <path d={line(points)} fill="none" stroke={props.color} stroke-width="2" />
    </svg>
  );
}

export function AreaChart(props: { points: Point[]; label: string; format: (n: number) => string }) {
  const width = 700;
  const height = 200;
  const xy = scale(props.points.map((p) => p.value), width, height, 10);
  if (xy.length < 2) return <p class="text-muted py-10 text-center">Not enough days to draw yet.</p>;
  const path = line(xy);
  const last = xy[xy.length - 1];
  const ticks = [...new Set([0, Math.floor((props.points.length - 1) / 2), props.points.length - 1])];
  return (
    <figure class="flex flex-col gap-2">
      <svg viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none" class="w-full h-[200px]" aria-hidden="true">
        {[50, 100, 150].map((y) => (
          <line key={y} x1="0" x2={width} y1={y} y2={y} stroke="#f0f0f3" />
        ))}
        <path d={`${path} L${width} ${height} L0 ${height} Z`} fill="#eef2ff" />
        <path d={path} fill="none" stroke="#2f55d4" stroke-width="2.5" vector-effect="non-scaling-stroke" />
        <circle cx={last[0]} cy={last[1]} r="5" fill="#2f55d4" />
      </svg>
      <div class="flex justify-between text-xs text-muted" aria-hidden="true">
        {ticks.map((i) => (
          <span key={i}>{props.points[i].label}</span>
        ))}
      </div>
      <table class="sr-only">
        <caption>{props.label}</caption>
        <tbody>
          {props.points.map((p) => (
            <tr key={p.label}>
              <th scope="row">{p.label}</th>
              <td>{props.format(p.value)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </figure>
  );
}
