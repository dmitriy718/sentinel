import { useEffect, useState, useCallback, useRef } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { ArrowLeft, Save, Loader2, AlertTriangle } from "lucide-react";
import { cn } from "@/lib/utils";
import ZoneCanvas, { type ZoneShape } from "@/components/ZoneCanvas";
import { useStreamTicket, getStreamUrl, getPreviewStreamUrl } from "@/hooks/useStreamTicket";
import {
  profiles,
  zones as zonesApi,
  type CameraProfile,
  type Zone,
} from "@/lib/api";

// ── Template data (mirrors CameraSetup) ─────────────────────────────────────

interface TemplateInfo {
  key: string;
  name: string;
  drawingTool: "rectangle" | "line";
  zoneTypes: string[];
  maxZones: number;
  instructions: string;
}

const TEMPLATES: Record<string, TemplateInfo> = {
  foot_traffic: {
    key: "foot_traffic",
    name: "Foot Traffic",
    drawingTool: "line",
    zoneTypes: ["entry_line"],
    maxZones: 4,
    instructions: "Tap two points across the doorway to create a counting line.",
  },
  restricted_area: {
    key: "restricted_area",
    name: "Restricted Area",
    drawingTool: "rectangle",
    zoneTypes: ["restricted"],
    maxZones: 3,
    instructions: "Draw a rectangle over the restricted area.",
  },
  merchandise_watch: {
    key: "merchandise_watch",
    name: "Merchandise Watch",
    drawingTool: "rectangle",
    zoneTypes: ["merchandise"],
    maxZones: 5,
    instructions: "Outline the merchandise display area.",
  },
  parking: {
    key: "parking",
    name: "Parking",
    drawingTool: "rectangle",
    zoneTypes: ["parking_spot"],
    maxZones: 50,
    instructions: "Draw a rectangle over each parking spot.",
  },
  property_boundary: {
    key: "property_boundary",
    name: "Property Boundary",
    drawingTool: "rectangle",
    zoneTypes: ["property"],
    maxZones: 2,
    instructions: "Outline the property boundary.",
  },
  anti_theft: {
    key: "anti_theft",
    name: "Anti-Theft",
    drawingTool: "rectangle",
    zoneTypes: ["checkout", "exit_zone"],
    maxZones: 4,
    instructions: "First outline checkout, then each exit.",
  },
  weapons_scan: {
    key: "weapons_scan",
    name: "Weapons Scan",
    drawingTool: "rectangle",
    zoneTypes: ["weapons_scan"],
    maxZones: 3,
    instructions: "Draw a rectangle over the scan area.",
  },
};

// ── Zone color map (mirrors ZoneCanvas) ─────────────────────────────────────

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

// ── Convert API Zone to ZoneShape ───────────────────────────────────────────

function zoneToShape(zone: Zone): ZoneShape {
  return {
    id: String(zone.id),
    name: zone.name,
    zone_type: zone.zone_type,
    points: zone.polygon,
    color: ZONE_COLORS[zone.zone_type] ?? "#94a3b8",
  };
}

// ── Main Component ──────────────────────────────────────────────────────────

export default function ZoneEditor() {
  const { id, profileId } = useParams<{ id: string; profileId: string }>();
  const navigate = useNavigate();
  const cameraId = Number(id);
  const numProfileId = Number(profileId);
  const streamTicket = useStreamTicket();

  // State
  const [profile, setProfile] = useState<CameraProfile | null>(null);
  const [template, setTemplate] = useState<TemplateInfo | null>(null);
  const [originalZones, setOriginalZones] = useState<Zone[]>([]);
  const [currentZones, setCurrentZones] = useState<ZoneShape[]>([]);
  const [polygonMode, setPolygonMode] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Track whether ZoneCanvas has loaded existing zones (to avoid re-passing)
  const existingZonesLoaded = useRef(false);

  // ── Fetch profile and zones ──
  useEffect(() => {
    let cancelled = false;

    async function fetchData() {
      try {
        const [profilesRes, zonesRes] = await Promise.all([
          profiles.list(cameraId),
          zonesApi.list({ profile_id: numProfileId }),
        ]);

        if (cancelled) return;

        const found = profilesRes.data.find((p) => p.id === numProfileId);
        if (!found) {
          setError("Profile not found.");
          setLoading(false);
          return;
        }

        setProfile(found);
        setTemplate(TEMPLATES[found.template] ?? null);
        setOriginalZones(zonesRes.data);

        // Convert API zones to ZoneShape format (normalized 0-1 coords)
        const shapes = zonesRes.data.map(zoneToShape);
        setCurrentZones(shapes);
        existingZonesLoaded.current = false;
      } catch (err: unknown) {
        if (cancelled) return;
        const e = err as { response?: { data?: { detail?: string } } };
        setError(
          e.response?.data?.detail || "Failed to load profile data.",
        );
      } finally {
        if (!cancelled) setLoading(false);
      }
    }

    fetchData();
    return () => {
      cancelled = true;
    };
  }, [cameraId, numProfileId]);

  // ── Zone change handler from canvas ──
  const handleZonesChange = useCallback((zones: ZoneShape[]) => {
    setCurrentZones(zones);
    existingZonesLoaded.current = true;
  }, []);

  // ── Save handler ──
  const handleSave = useCallback(async () => {
    setSaving(true);
    setError(null);

    try {
      const originalIds = new Set(originalZones.map((z) => String(z.id)));
      const currentIds = new Set(currentZones.map((z) => z.id));

      // 1. Delete removed zones
      for (const zone of originalZones) {
        if (!currentIds.has(String(zone.id))) {
          await zonesApi.delete(zone.id);
        }
      }

      // 2. Update existing zones that changed
      for (const shape of currentZones) {
        if (originalIds.has(shape.id)) {
          const original = originalZones.find((z) => String(z.id) === shape.id);
          if (!original) continue;

          const changed =
            original.name !== shape.name ||
            JSON.stringify(original.polygon) !== JSON.stringify(shape.points);

          if (changed) {
            await zonesApi.update(Number(shape.id), {
              name: shape.name,
              polygon: shape.points,
            });
          }
        }
      }

      // 3. Create new zones
      for (const shape of currentZones) {
        if (!originalIds.has(shape.id)) {
          await zonesApi.create({
            profile_id: numProfileId,
            name: shape.name,
            zone_type: shape.zone_type,
            polygon: shape.points,
          });
        }
      }

      navigate(`/cameras/${cameraId}/profiles`);
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } } };
      setError(e.response?.data?.detail || "Failed to save zones. Please try again.");
      setSaving(false);
    }
  }, [originalZones, currentZones, numProfileId, cameraId, navigate]);

  // ── Determine drawing tool ──
  const drawingTool: "rectangle" | "polygon" | "line" = template
    ? template.drawingTool === "line"
      ? "line"
      : polygonMode
        ? "polygon"
        : "rectangle"
    : "rectangle";

  // ── Active zone type (rotate through template zoneTypes) ──
  const activeZoneType = template
    ? template.zoneTypes[
        Math.min(currentZones.length, template.zoneTypes.length - 1)
      ] ?? template.zoneTypes[0] ?? "zone"
    : "zone";

  // ── Existing zones to pass to canvas (only on first load) ──
  const existingForCanvas = !existingZonesLoaded.current && currentZones.length > 0
    ? currentZones
    : undefined;

  // ── Loading state ──
  if (loading) {
    return (
      <div className="space-y-6 animate-fade-in max-w-5xl">
        <div>
          <h1 className="text-2xl font-display font-bold text-white">
            Edit Zones
          </h1>
          <p className="text-sm text-slate-400 mt-1">
            Camera {cameraId}
          </p>
        </div>
        <div className="flex items-center justify-center py-20">
          <Loader2 className="w-6 h-6 animate-spin text-slate-500" />
          <span className="ml-3 text-slate-500">Loading zone editor...</span>
        </div>
      </div>
    );
  }

  // ── Error state (no profile) ──
  if (!profile || !template) {
    return (
      <div className="space-y-6 animate-fade-in max-w-5xl">
        <div>
          <h1 className="text-2xl font-display font-bold text-white">
            Edit Zones
          </h1>
        </div>
        <div
          className="rounded-lg px-4 py-3 text-sm text-red-400"
          style={{
            background: "rgba(239, 68, 68, 0.08)",
            border: "1px solid rgba(239, 68, 68, 0.15)",
          }}
        >
          {error || "Profile or template not found."}
        </div>
        <button
          onClick={() => navigate(`/cameras/${cameraId}/profiles`)}
          className="btn-ghost text-xs py-2 inline-flex items-center gap-1.5"
        >
          <ArrowLeft className="w-3.5 h-3.5" />
          Back to Profiles
        </button>
      </div>
    );
  }

  return (
    <div className="space-y-6 animate-fade-in max-w-5xl">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-display font-bold text-white">
            Edit Zones
          </h1>
          <p className="text-sm text-slate-400 mt-1">
            Camera {cameraId} &mdash; {profile.name} ({template.name})
          </p>
        </div>
      </div>

      {/* Error banner */}
      {error && (
        <div
          className="rounded-lg px-4 py-3 text-sm text-red-400 animate-slide-in-up flex items-start gap-2"
          style={{
            background: "rgba(239, 68, 68, 0.08)",
            border: "1px solid rgba(239, 68, 68, 0.15)",
          }}
        >
          <AlertTriangle className="w-4 h-4 flex-shrink-0 mt-0.5" />
          {error}
        </div>
      )}

      {/* Instructions */}
      <div
        className="rounded-lg px-4 py-3 flex items-start gap-3"
        style={{
          background: "rgba(245, 158, 11, 0.04)",
          border: "1px solid rgba(245, 158, 11, 0.1)",
        }}
      >
        <span className="text-sm text-horizon-400 font-medium flex-shrink-0">Tip</span>
        <p className="text-sm text-slate-400">{template.instructions} Press Delete to remove a selected zone. Press Escape to cancel drawing.</p>
      </div>

      {/* Canvas */}
      <div
        className="rounded-xl overflow-hidden"
        style={{ border: "1px solid rgba(42, 53, 72, 0.4)" }}
      >
        <ZoneCanvas
          streamUrl={getStreamUrl(cameraId, streamTicket)}
          previewStreamUrl={getPreviewStreamUrl(cameraId, streamTicket)}
          drawingTool={drawingTool}
          existingZones={existingForCanvas}
          zoneType={activeZoneType}
          onZonesChange={handleZonesChange}
        />
      </div>

      {/* Zone count + controls */}
      <div className="flex items-center justify-between flex-wrap gap-3">
        <div className="flex items-center gap-4">
          <p className="text-sm text-slate-400">
            <span className="text-slate-200 font-medium">
              {currentZones.length}
            </span>{" "}
            of{" "}
            <span className="text-slate-200 font-medium">
              {template.maxZones}
            </span>{" "}
            zones
          </p>

          {/* Polygon mode toggle (only for rectangle templates) */}
          {template.drawingTool === "rectangle" && (
            <label className="flex items-center gap-2 text-sm text-slate-400 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={polygonMode}
                onChange={(e) => setPolygonMode(e.target.checked)}
                className="rounded border-slate-600 bg-slate-800 text-horizon-500 focus:ring-horizon-500/30"
              />
              <span>Advanced: Polygon mode</span>
            </label>
          )}
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={() => navigate(`/cameras/${cameraId}/profiles`)}
            className="btn-ghost text-xs py-2 flex items-center gap-1.5"
          >
            <ArrowLeft className="w-3.5 h-3.5" />
            Cancel
          </button>
          <button
            onClick={handleSave}
            disabled={saving}
            className={cn(
              "text-xs py-2 flex items-center gap-1.5",
              saving ? "btn-ghost opacity-50 cursor-not-allowed" : "btn-primary",
            )}
          >
            {saving ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <Save className="w-3.5 h-3.5" />
            )}
            Save Zones
          </button>
        </div>
      </div>
    </div>
  );
}
