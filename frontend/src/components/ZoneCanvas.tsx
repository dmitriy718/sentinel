import {
  useState,
  useRef,
  useEffect,
  useCallback,
} from "react";
import { Stage, Layer, Line, Circle, Group, Text } from "react-konva";
import type Konva from "konva";
import { ZONE_COLORS, defaultZoneName } from "@/lib/patterns";

// ── Public types ──────────────────────────────────────────────────────────────

export interface ZoneShape {
  id: string;
  name: string;
  zone_type: string;
  points: [number, number][]; // Normalized 0-1 coordinates
  color: string;
  config?: Record<string, unknown> | null;
}

interface ZoneCanvasProps {
  streamUrl: string; // MJPEG feed URL (pipeline stream)
  previewStreamUrl?: string; // Fallback preview stream URL (direct capture)
  drawingTool: "rectangle" | "polygon" | "line";
  existingZones?: ZoneShape[];
  zoneType: string;
  zoneConfig?: Record<string, unknown> | null;
  onZonesChange: (zones: ZoneShape[]) => void;
}

// ── Geometry helpers ──────────────────────────────────────────────────────────

type Pt = [number, number];

function cross(o: Pt, a: Pt, b: Pt): number {
  return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
}

function onSegment(p: Pt, q: Pt, r: Pt): boolean {
  return (
    Math.min(p[0], r[0]) <= q[0] + 1e-9 &&
    q[0] <= Math.max(p[0], r[0]) + 1e-9 &&
    Math.min(p[1], r[1]) <= q[1] + 1e-9 &&
    q[1] <= Math.max(p[1], r[1]) + 1e-9
  );
}

function segmentsIntersect(a1: Pt, a2: Pt, b1: Pt, b2: Pt): boolean {
  const d1 = cross(b1, b2, a1);
  const d2 = cross(b1, b2, a2);
  const d3 = cross(a1, a2, b1);
  const d4 = cross(a1, a2, b2);
  if (((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0)) &&
      ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0))) {
    return true;
  }
  if (Math.abs(d1) < 1e-9 && onSegment(b1, a1, b2)) return true;
  if (Math.abs(d2) < 1e-9 && onSegment(b1, a2, b2)) return true;
  if (Math.abs(d3) < 1e-9 && onSegment(a1, b1, a2)) return true;
  if (Math.abs(d4) < 1e-9 && onSegment(a1, b2, a2)) return true;
  return false;
}

function isSelfIntersecting(points: Pt[]): boolean {
  const n = points.length;
  if (n < 4) return false;
  for (let i = 0; i < n; i++) {
    const a1 = points[i]!;
    const a2 = points[(i + 1) % n]!;
    for (let j = i + 2; j < n; j++) {
      if (i === 0 && j === n - 1) continue; // adjacent closing edge
      const b1 = points[j]!;
      const b2 = points[(j + 1) % n]!;
      if (segmentsIntersect(a1, a2, b1, b2)) return true;
    }
  }
  return false;
}

function dist(a: Pt, b: Pt): number {
  return Math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2);
}

function polygonAreaNormalized(pts: Pt[], canvasW: number, canvasH: number): number {
  // Shoelace formula on normalized coordinates
  const norm = pts.map(([x, y]) => [x / canvasW, y / canvasH] as Pt);
  const n = norm.length;
  if (n < 3) return 0;
  let area = 0;
  for (let i = 0; i < n; i++) {
    const j = (i + 1) % n;
    area += norm[i]![0] * norm[j]![1];
    area -= norm[j]![0] * norm[i]![1];
  }
  return Math.abs(area) / 2;
}

const MAX_ZONE_AREA = 0.80;

function hexToRgba(hex: string, alpha: number): string {
  const r = parseInt(hex.slice(1, 3), 16);
  const g = parseInt(hex.slice(3, 5), 16);
  const b = parseInt(hex.slice(5, 7), 16);
  return `rgba(${r},${g},${b},${alpha})`;
}

// ── Drawing state types ───────────────────────────────────────────────────────

interface RectDrawing {
  tool: "rectangle";
  start: Pt;
  current: Pt;
}

interface PolygonDrawing {
  tool: "polygon";
  vertices: Pt[];
  cursor: Pt;
  invalid: boolean;
}

interface LineDrawing {
  tool: "line";
  start: Pt;
  cursor: Pt | null;
}

type DrawingState = RectDrawing | PolygonDrawing | LineDrawing | null;

// ── Component ─────────────────────────────────────────────────────────────────

let nextZoneId = 1;
function genId(): string {
  return `zone_${Date.now()}_${nextZoneId++}`;
}

export default function ZoneCanvas({
  streamUrl,
  previewStreamUrl,
  drawingTool,
  existingZones,
  zoneType,
  zoneConfig,
  onZonesChange,
}: ZoneCanvasProps) {
  // ── Refs ──
  const containerRef = useRef<HTMLDivElement>(null);
  const imgRef = useRef<HTMLImageElement>(null);

  // ── Stream fallback state ──
  const [usePreview, setUsePreview] = useState(false);
  const streamErrorCount = useRef(0);
  const activeUrl = usePreview && previewStreamUrl ? previewStreamUrl : streamUrl;

  // ── Canvas dimensions ──
  const [canvasSize, setCanvasSize] = useState<{ w: number; h: number }>({
    w: 640,
    h: 360,
  });
  const [naturalSize, setNaturalSize] = useState<{ w: number; h: number }>({
    w: 1920,
    h: 1080,
  });

  // ── Zones (pixel-space) ──
  const [zones, setZones] = useState<ZoneShape[]>([]);
  const [selectedIdx, setSelectedIdx] = useState<number | null>(null);
  const [drawing, setDrawing] = useState<DrawingState>(null);

  // Track whether we're currently mouse-dragging (rectangle tool)
  const isDragging = useRef(false);

  // ── Coordinate helpers ──
  const normalize = useCallback(
    (pts: Pt[]): Pt[] =>
      pts.map(([x, y]) => [x / canvasSize.w, y / canvasSize.h] as Pt),
    [canvasSize],
  );

  const denormalize = useCallback(
    (pts: Pt[]): Pt[] =>
      pts.map(([x, y]) => [x * canvasSize.w, y * canvasSize.h] as Pt),
    [canvasSize],
  );

  // ── Emit normalised zones upstream ──
  const emitZones = useCallback(
    (pixelZones: ZoneShape[]) => {
      const normalised = pixelZones.map((z) => ({
        ...z,
        points: normalize(z.points) as [number, number][],
      }));
      onZonesChange(normalised);
    },
    [normalize, onZonesChange],
  );

  // ── Load existing zones (denormalize on mount / resize) ──
  useEffect(() => {
    if (!existingZones || existingZones.length === 0) return;
    const pixel = existingZones.map((z) => ({
      ...z,
      points: denormalize(z.points) as [number, number][],
    }));
    // Prop-to-editor synchronization is intentional when the canvas size changes.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setZones(pixel);
    // We intentionally only re-run when canvasSize or existingZones change
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [existingZones, canvasSize.w, canvasSize.h]);

  // ── Measure container & maintain aspect ratio ──
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const measure = () => {
      const containerW = container.clientWidth;
      if (containerW === 0) return;
      const aspect = naturalSize.w / naturalSize.h;
      const w = containerW;
      const h = Math.round(containerW / aspect);
      setCanvasSize({ w, h });
    };

    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(container);
    return () => ro.disconnect();
  }, [naturalSize]);

  // ── Image load → get natural dimensions ──
  const handleImgLoad = useCallback(() => {
    const img = imgRef.current;
    if (!img) return;
    if (img.naturalWidth > 0 && img.naturalHeight > 0) {
      setNaturalSize({ w: img.naturalWidth, h: img.naturalHeight });
    }
  }, []);

  // ── Pointer position helper ──
  const getPos = useCallback(
    (stage: Konva.Stage): Pt | null => {
      const p = stage.getPointerPosition();
      if (!p) return null;
      return [
        Math.max(0, Math.min(p.x, canvasSize.w)),
        Math.max(0, Math.min(p.y, canvasSize.h)),
      ] as Pt;
    },
    [canvasSize],
  );

  // ── Color for zone type ──
  const colorFor = useCallback(
    (zt: string) => ZONE_COLORS[zt] ?? "#94a3b8",
    [],
  );

  // ── Rectangle tool handlers ──
  const handleMouseDown = useCallback(
    (e: Konva.KonvaEventObject<MouseEvent>) => {
      if (drawingTool !== "rectangle") return;
      // Ignore if clicking on a shape / handle
      if (e.target !== e.target.getStage()) return;
      const pos = getPos(e.target.getStage()!);
      if (!pos) return;
      isDragging.current = true;
      setDrawing({ tool: "rectangle", start: pos, current: pos });
      setSelectedIdx(null);
    },
    [drawingTool, getPos],
  );

  const handleMouseMove = useCallback(
    (e: Konva.KonvaEventObject<MouseEvent>) => {
      const stage = e.target.getStage();
      if (!stage) return;
      const pos = getPos(stage);
      if (!pos) return;

      setDrawing((prev) => {
        if (!prev) return prev;
        if (prev.tool === "rectangle" && isDragging.current) {
          return { ...prev, current: pos };
        }
        if (prev.tool === "polygon") {
          return { ...prev, cursor: pos };
        }
        if (prev.tool === "line" && prev.start) {
          return { ...prev, cursor: pos };
        }
        return prev;
      });
    },
    [getPos],
  );

  const handleMouseUp = useCallback(
    () => {
      if (drawingTool !== "rectangle" || !isDragging.current) return;
      isDragging.current = false;

      setDrawing((prev) => {
        if (!prev || prev.tool !== "rectangle") return null;
        const { start, current } = prev;
        const minX = Math.min(start[0], current[0]);
        const minY = Math.min(start[1], current[1]);
        const maxX = Math.max(start[0], current[0]);
        const maxY = Math.max(start[1], current[1]);

        // Require minimum 10px size
        if (maxX - minX < 10 || maxY - minY < 10) return null;

        // Reject zones covering more than 80% of the frame
        const zoneW = (maxX - minX) / canvasSize.w;
        const zoneH = (maxY - minY) / canvasSize.h;
        const zoneArea = zoneW * zoneH;
        if (zoneArea > 0.80) {
          alert(
            `Zone covers ${Math.round(zoneArea * 100)}% of the frame — too large.\n\n` +
            `Draw a smaller zone over just the area you want to monitor (max 80%).`
          );
          return null;
        }

        const pts: Pt[] = [
          [minX, minY],
          [maxX, minY],
          [maxX, maxY],
          [minX, maxY],
        ];

        const zone: ZoneShape = {
          id: genId(),
          name: defaultZoneName(zoneType, "zone"),
          zone_type: zoneType,
          points: pts,
          color: colorFor(zoneType),
          ...(zoneConfig ? { config: zoneConfig } : {}),
        };

        setZones((prev) => {
          const next = [...prev, zone];
          // Defer emit to avoid state-during-render
          queueMicrotask(() => emitZones(next));
          return next;
        });
        setSelectedIdx(null);
        return null;
      });
    },
    [drawingTool, zoneType, zoneConfig, colorFor, emitZones, canvasSize.h, canvasSize.w],
  );

  // ── Click handler (polygon & line tools) ──
  const handleClick = useCallback(
    (e: Konva.KonvaEventObject<MouseEvent>) => {
      if (drawingTool === "rectangle") return;
      // Only respond to clicks on the Stage background
      if (e.target !== e.target.getStage()) return;
      const stage = e.target.getStage();
      if (!stage) return;
      const pos = getPos(stage);
      if (!pos) return;

      if (drawingTool === "line") {
        setDrawing((prev) => {
          if (!prev || prev.tool !== "line") {
            // First click - start line
            return { tool: "line", start: pos, cursor: null };
          }
          // Second click - commit line
          const zone: ZoneShape = {
            id: genId(),
            name: defaultZoneName(zoneType, "line"),
            zone_type: zoneType,
            points: [prev.start, pos],
            color: colorFor(zoneType),
            ...(zoneConfig ? { config: zoneConfig } : {}),
          };
          setZones((z) => {
            const next = [...z, zone];
            queueMicrotask(() => emitZones(next));
            return next;
          });
          setSelectedIdx(null);
          return null;
        });
        return;
      }

      if (drawingTool === "polygon") {
        setDrawing((prev) => {
          if (!prev || prev.tool !== "polygon") {
            // First vertex
            return { tool: "polygon", vertices: [pos], cursor: pos, invalid: false };
          }
          const verts = prev.vertices;
          // Close polygon: click near first vertex (within 15px)
          if (verts.length >= 3 && dist(pos, verts[0]!) < 15) {
            // Self-intersection check
            if (isSelfIntersecting(verts)) {
              return { ...prev, invalid: true };
            }
            // Area check — reject zones covering >80% of frame
            const area = polygonAreaNormalized(verts, canvasSize.w, canvasSize.h);
            if (area > MAX_ZONE_AREA) {
              alert(
                `Zone covers ${Math.round(area * 100)}% of the frame — too large.\n\n` +
                `Draw a smaller zone over just the area you want to monitor (max 80%).`
              );
              return null;
            }
            const zone: ZoneShape = {
              id: genId(),
              name: defaultZoneName(zoneType, "zone"),
              zone_type: zoneType,
              points: verts,
              color: colorFor(zoneType),
              ...(zoneConfig ? { config: zoneConfig } : {}),
            };
            setZones((z) => {
              const next = [...z, zone];
              queueMicrotask(() => emitZones(next));
              return next;
            });
            setSelectedIdx(null);
            return null;
          }
          // Add vertex
          return { ...prev, vertices: [...verts, pos], invalid: false };
        });
      }
    },
    [drawingTool, zoneType, zoneConfig, colorFor, emitZones, getPos, canvasSize.h, canvasSize.w],
  );

  // ── Double-click to close polygon ──
  const handleDblClick = useCallback(
    () => {
      if (drawingTool !== "polygon") return;
      setDrawing((prev) => {
        if (!prev || prev.tool !== "polygon") return prev;
        const verts = prev.vertices;
        if (verts.length < 3) return prev;
        if (isSelfIntersecting(verts)) {
          return { ...prev, invalid: true };
        }
        const area = polygonAreaNormalized(verts, canvasSize.w, canvasSize.h);
        if (area > MAX_ZONE_AREA) {
          alert(
            `Zone covers ${Math.round(area * 100)}% of the frame — too large.\n\n` +
            `Draw a smaller zone over just the area you want to monitor (max 80%).`
          );
          return null;
        }
        const zone: ZoneShape = {
          id: genId(),
          name: defaultZoneName(zoneType, "zone"),
          zone_type: zoneType,
          points: verts,
          color: colorFor(zoneType),
          ...(zoneConfig ? { config: zoneConfig } : {}),
        };
        setZones((z) => {
          const next = [...z, zone];
          queueMicrotask(() => emitZones(next));
          return next;
        });
        setSelectedIdx(null);
        return null;
      });
    },
    [drawingTool, zoneType, zoneConfig, colorFor, emitZones, canvasSize.h, canvasSize.w],
  );

  // ── Handle drag on zone vertices ──
  const handleVertexDrag = useCallback(
    (zoneIdx: number, ptIdx: number, x: number, y: number) => {
      setZones((prev) => {
        const next = prev.map((z, i) => {
          if (i !== zoneIdx) return z;
          const pts = [...z.points] as Pt[];
          pts[ptIdx] = [
            Math.max(0, Math.min(x, canvasSize.w)),
            Math.max(0, Math.min(y, canvasSize.h)),
          ];
          return { ...z, points: pts };
        });
        queueMicrotask(() => emitZones(next));
        return next;
      });
    },
    [canvasSize, emitZones],
  );

  // ── Select a zone by clicking its shape ──
  const handleShapeClick = useCallback(
    (idx: number, e: Konva.KonvaEventObject<MouseEvent>) => {
      e.cancelBubble = true; // prevent Stage click
      setSelectedIdx(idx);
    },
    [],
  );

  // ── Delete selected zone with keyboard ──
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if ((e.key === "Delete" || e.key === "Backspace") && selectedIdx !== null) {
        setZones((prev) => {
          const next = prev.filter((_, i) => i !== selectedIdx);
          queueMicrotask(() => emitZones(next));
          return next;
        });
        setSelectedIdx(null);
      }
      // Escape cancels current drawing
      if (e.key === "Escape") {
        setDrawing(null);
        isDragging.current = false;
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [selectedIdx, emitZones]);

  // ── Flatten points for Konva <Line> ──
  const flatPts = (pts: Pt[]): number[] => pts.flatMap(([x, y]) => [x, y]);

  // ── Render ──
  return (
    <div ref={containerRef} className="relative w-full overflow-hidden rounded-lg bg-black" style={{ height: canvasSize.h }}>
      {/* MJPEG camera feed — falls back to preview stream if pipeline unavailable */}
      {activeUrl && (
        <img
          ref={imgRef}
          src={activeUrl}
          onLoad={() => {
            streamErrorCount.current = 0;
            handleImgLoad();
          }}
          onError={() => {
            streamErrorCount.current += 1;
            // After 2 consecutive errors on the main stream, try the preview stream
            if (!usePreview && previewStreamUrl && streamErrorCount.current >= 2) {
              setUsePreview(true);
              streamErrorCount.current = 0;
            }
          }}
          className="absolute inset-0 w-full"
          style={{ height: canvasSize.h, objectFit: "cover" }}
          alt="Camera feed"
          draggable={false}
        />
      )}
      {!activeUrl && (
        <div
          className="absolute inset-0 flex items-center justify-center text-gray-400"
        >
          Connecting to camera...
        </div>
      )}
      {/* Preview mode indicator */}
      {usePreview && activeUrl && (
        <div className="absolute top-2 left-2 z-10 px-2 py-1 rounded text-xs font-medium bg-amber-500/80 text-white">
          Preview Mode — Pipeline not running
        </div>
      )}

      {/* Konva stage overlay — transparent canvas on top of camera feed */}
      <Stage
        width={canvasSize.w}
        height={canvasSize.h}
        className="absolute inset-0"
        style={{ background: "transparent", cursor: drawingTool === "rectangle" ? "crosshair" : "default" }}
        onMouseDown={handleMouseDown}
        onMouseMove={handleMouseMove}
        onMouseUp={handleMouseUp}
        onClick={handleClick}
        onDblClick={handleDblClick}
      >
        {/* Drawing layer — completed shapes */}
        <Layer>
          {zones.map((zone, zIdx) => {
            const isSelected = selectedIdx === zIdx;
            const color = zone.color;
            const fill = hexToRgba(color, isSelected ? 0.45 : 0.3);
            const strokeWidth = isSelected ? 3 : 2;
            const isLine = zone.points.length === 2;

            return (
              <Group key={zone.id}>
                {/* Shape fill + stroke */}
                <Line
                  points={flatPts(zone.points)}
                  closed={!isLine}
                  fill={isLine ? undefined : fill}
                  stroke={color}
                  strokeWidth={strokeWidth}
                  onClick={(e) => handleShapeClick(zIdx, e)}
                  hitStrokeWidth={12}
                />
                {/* Zone name label */}
                {zone.points.length > 0 && (
                  <Text
                    x={zone.points[0]![0] + 4}
                    y={zone.points[0]![1] - 18}
                    text={zone.name}
                    fontSize={12}
                    fill="#fff"
                    shadowColor="#000"
                    shadowBlur={2}
                    shadowOffsetX={1}
                    shadowOffsetY={1}
                    listening={false}
                  />
                )}
              </Group>
            );
          })}

          {/* Drawing in-progress preview */}
          {drawing?.tool === "rectangle" && (
            <Line
              points={(() => {
                const { start, current } = drawing;
                const x1 = Math.min(start[0], current[0]);
                const y1 = Math.min(start[1], current[1]);
                const x2 = Math.max(start[0], current[0]);
                const y2 = Math.max(start[1], current[1]);
                return [x1, y1, x2, y1, x2, y2, x1, y2];
              })()}
              closed
              stroke={colorFor(zoneType)}
              strokeWidth={2}
              dash={[6, 4]}
              listening={false}
            />
          )}

          {drawing?.tool === "polygon" && drawing.vertices.length > 0 && (
            <>
              {/* Completed edges */}
              <Line
                points={flatPts(drawing.vertices)}
                closed={false}
                stroke={drawing.invalid ? "#ef4444" : colorFor(zoneType)}
                strokeWidth={2}
                dash={[6, 4]}
                listening={false}
              />
              {/* Cursor-following line */}
              <Line
                points={[
                  drawing.vertices[drawing.vertices.length - 1]![0],
                  drawing.vertices[drawing.vertices.length - 1]![1],
                  drawing.cursor[0],
                  drawing.cursor[1],
                ]}
                stroke={drawing.invalid ? "#ef4444" : colorFor(zoneType)}
                strokeWidth={1}
                dash={[4, 4]}
                listening={false}
              />
              {/* First-vertex indicator */}
              {drawing.vertices.length >= 3 && (
                <Circle
                  x={drawing.vertices[0]![0]}
                  y={drawing.vertices[0]![1]}
                  radius={8}
                  fill={hexToRgba(colorFor(zoneType), 0.3)}
                  stroke={colorFor(zoneType)}
                  strokeWidth={1}
                  listening={false}
                />
              )}
              {/* Vertex dots */}
              {drawing.vertices.map((v, i) => (
                <Circle
                  key={i}
                  x={v[0]}
                  y={v[1]}
                  radius={4}
                  fill={colorFor(zoneType)}
                  listening={false}
                />
              ))}
            </>
          )}

          {drawing?.tool === "line" && drawing.cursor && (
            <Line
              points={[drawing.start[0], drawing.start[1], drawing.cursor[0], drawing.cursor[1]]}
              stroke={colorFor(zoneType)}
              strokeWidth={2}
              dash={[6, 4]}
              listening={false}
            />
          )}
        </Layer>

        {/* UI layer — drag handles */}
        <Layer>
          {zones.map((zone, zIdx) =>
            zone.points.map((pt, pIdx) => (
              <Circle
                key={`${zone.id}-h-${pIdx}`}
                x={pt[0]}
                y={pt[1]}
                radius={8}
                fill="#ffffff"
                stroke="#6b7280"
                strokeWidth={1}
                draggable
                onDragMove={(e) => {
                  const node = e.target;
                  handleVertexDrag(zIdx, pIdx, node.x(), node.y());
                }}
                onMouseEnter={(e) => {
                  const container = e.target.getStage()?.container();
                  if (container) container.style.cursor = "grab";
                }}
                onMouseLeave={(e) => {
                  const container = e.target.getStage()?.container();
                  if (container) {
                    container.style.cursor =
                      drawingTool === "rectangle" ? "crosshair" : "default";
                  }
                }}
              />
            )),
          )}

          {/* Line tool: start-point indicator */}
          {drawing?.tool === "line" && !drawing.cursor && (
            <Circle
              x={drawing.start[0]}
              y={drawing.start[1]}
              radius={6}
              fill={colorFor(zoneType)}
              stroke="#fff"
              strokeWidth={2}
              listening={false}
            />
          )}
        </Layer>
      </Stage>
    </div>
  );
}
