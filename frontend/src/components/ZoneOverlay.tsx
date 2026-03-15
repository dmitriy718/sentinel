import { Stage, Layer, Line, Text, Group } from "react-konva";
import type { Zone } from "@/lib/api";

// ── Props ────────────────────────────────────────────────────────────────────

interface ZoneOverlayProps {
  zones: Zone[];
  containerWidth: number;
  containerHeight: number;
}

// ── Zone color map ───────────────────────────────────────────────────────────

const ZONE_COLORS: Record<string, string> = {
  restricted: "#ef4444",
  entry_line: "#22c55e",
  parking_spot: "#3b82f6",
  merchandise: "#f59e0b",
  checkout: "#8b5cf6",
  property: "#06b6d4",
  exit_zone: "#f97316",
  weapons_scan: "#dc2626",
};

// ── Helpers ──────────────────────────────────────────────────────────────────

function hexToRgba(hex: string, alpha: number): string {
  const r = parseInt(hex.slice(1, 3), 16);
  const g = parseInt(hex.slice(3, 5), 16);
  const b = parseInt(hex.slice(5, 7), 16);
  return `rgba(${r},${g},${b},${alpha})`;
}

function centroid(points: [number, number][]): [number, number] {
  const n = points.length;
  if (n === 0) return [0, 0];
  const sumX = points.reduce((acc, p) => acc + p[0], 0);
  const sumY = points.reduce((acc, p) => acc + p[1], 0);
  return [sumX / n, sumY / n];
}

// ── Component ────────────────────────────────────────────────────────────────

export default function ZoneOverlay({
  zones,
  containerWidth,
  containerHeight,
}: ZoneOverlayProps) {
  return (
    <Stage
      width={containerWidth}
      height={containerHeight}
      style={{ position: "absolute", top: 0, left: 0, pointerEvents: "none" }}
      listening={false}
    >
      <Layer>
        {zones.map((zone) => {
          const color = ZONE_COLORS[zone.zone_type] ?? "#94a3b8";
          const fill = hexToRgba(color, 0.2);

          // Denormalize polygon from 0-1 to pixel space
          const pixelPoints: [number, number][] = zone.polygon.map(
            ([x, y]) => [x * containerWidth, y * containerHeight] as [number, number],
          );

          const flatPoints = pixelPoints.flatMap(([x, y]) => [x, y]);
          const [cx, cy] = centroid(pixelPoints);

          return (
            <Group key={zone.id}>
              <Line
                points={flatPoints}
                closed
                fill={fill}
                stroke={color}
                strokeWidth={2}
                listening={false}
              />
              <Text
                x={cx}
                y={cy}
                text={zone.name}
                fontSize={13}
                fill="#ffffff"
                shadowColor="#000000"
                shadowBlur={4}
                shadowOffsetX={1}
                shadowOffsetY={1}
                offsetX={0}
                offsetY={6}
                listening={false}
              />
            </Group>
          );
        })}
      </Layer>
    </Stage>
  );
}
