/** A QR code drawn as SVG in the browser, so what it holds (like a sign-in key) never leaves the page. */
import { useMemo } from "preact/hooks";
import { encode } from "uqr";

export function QrCode(props: { value: string; label: string; size?: number }) {
  const { path, width } = useMemo(() => {
    // Medium error correction; a 4-module quiet zone, as the QR spec asks, so phones read it fast.
    const qr = encode(props.value, { ecc: "M", border: 4 });
    let d = "";
    qr.data.forEach((row, y) =>
      row.forEach((dark, x) => {
        if (dark) d += `M${x} ${y}h1v1h-1z`;
      }),
    );
    return { path: d, width: qr.size };
  }, [props.value]);

  const size = props.size ?? 192;
  return (
    <svg
      role="img"
      aria-label={props.label}
      width={size}
      height={size}
      viewBox={`0 0 ${width} ${width}`}
      shape-rendering="crispEdges"
      class="bg-white rounded-lg border border-line"
    >
      <path d={path} fill="#000" />
    </svg>
  );
}
