import { useEffect, useState, useCallback } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { ArrowLeft, Save, Loader2, AlertTriangle, Trash2 } from "lucide-react";
import { cn } from "@/lib/utils";
import ZoneCanvas, { type ZoneShape } from "@/components/ZoneCanvas";
import { useOptionalToast } from "@/components/ToastContext";
import { useStreamTicket, getStreamUrl, getPreviewStreamUrl } from "@/hooks/useStreamTicket";
import {
  PATTERN_CATALOG,
  PATTERN_KEYS,
  PROFILE_TEMPLATES_META,
  ZONE_COLORS,
  type ProfileTemplateMeta,
} from "@/lib/patterns";
import {
  isPendingApproval,
  profiles,
  zones as zonesApi,
  type CameraProfile,
  type ProfileTemplate,
  type Zone,
} from "@/lib/api";

// ── Template data (authoritative 11-template catalog merged with /api/profile-templates) ──

type TemplateInfo = ProfileTemplateMeta;

const TEMPLATES: Record<string, TemplateInfo> = PROFILE_TEMPLATES_META;

function mergeTemplateFromApi(
  key: string,
  apiTemplates: ProfileTemplate[] | null | undefined,
): TemplateInfo | null {
  const fallback = TEMPLATES[key];
  const fromApi = apiTemplates?.find((item) => item.key === key);
  if (!fromApi && !fallback) return null;
  if (!fromApi) return fallback;
  return {
    key: fromApi.key,
    name: fromApi.name || fallback?.name || fromApi.key,
    description: fromApi.description || fallback?.description || "",
    icon: fromApi.icon || fallback?.icon || "◫",
    color: fromApi.color || fallback?.color || "#94a3b8",
    drawingTool: fromApi.drawing_tool === "line" ? "line" : "rectangle",
    zoneTypes: fromApi.zone_types?.length ? fromApi.zone_types : (fallback?.zoneTypes ?? ["restricted"]),
    minZones: fromApi.min_zones ?? fallback?.minZones ?? 1,
    maxZones: fromApi.max_zones ?? fallback?.maxZones ?? 4,
    instructions: fromApi.instructions || fallback?.instructions || "Draw a detection zone.",
  };
}

const PATTERN_ZONE_TYPES = new Set(["pattern_exclusion", "pattern_dwell"]);

// ── Convert API Zone to ZoneShape ───────────────────────────────────────────

function zoneToShape(zone: Zone): ZoneShape {
  return {
    id: String(zone.id),
    name: zone.name,
    zone_type: zone.zone_type,
    points: zone.polygon,
    color: ZONE_COLORS[zone.zone_type] ?? "#94a3b8",
    config: zone.config,
  };
}

// ── Main Component ──────────────────────────────────────────────────────────

export default function ZoneEditor() {
  const { id, profileId } = useParams<{ id: string; profileId: string }>();
  const navigate = useNavigate();
  const { addToast } = useOptionalToast();
  const cameraId = Number(id);
  const numProfileId = Number(profileId);
  const streamTicket = useStreamTicket(cameraId, "stream");
  const previewTicket = useStreamTicket(cameraId, "preview");

  // State
  const [profile, setProfile] = useState<CameraProfile | null>(null);
  const [template, setTemplate] = useState<TemplateInfo | null>(null);
  const [originalZones, setOriginalZones] = useState<Zone[]>([]);
  const [currentZones, setCurrentZones] = useState<ZoneShape[]>([]);
  const [polygonMode, setPolygonMode] = useState(false);
  const [zoneMode, setZoneMode] = useState<"template" | "pattern_exclusion" | "pattern_dwell">("template");
  const [excludedPatterns, setExcludedPatterns] = useState<string[]>([...PATTERN_KEYS]);
  const [dwellSecondsInput, setDwellSecondsInput] = useState<string>("300");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // ── Fetch profile and zones ──
  useEffect(() => {
    let cancelled = false;

    async function fetchData() {
      try {
        const [profilesRes, zonesRes, templatesRes] = await Promise.all([
          profiles.list(cameraId),
          zonesApi.list({ profile_id: numProfileId }),
          profiles.listTemplates().catch(() => null),
        ]);

        if (cancelled) return;

        const found = profilesRes.data.find((p) => p.id === numProfileId);
        if (!found) {
          setError("Profile not found.");
          setLoading(false);
          return;
        }

        setProfile(found);
        setTemplate(mergeTemplateFromApi(found.template, templatesRes?.data));
        setOriginalZones(zonesRes.data);

        // Convert API zones to ZoneShape format (normalized 0-1 coords)
        const shapes = zonesRes.data.map(zoneToShape);
        setCurrentZones(shapes);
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
  }, []);

  // ── Save handler ──
  const handleSave = useCallback(async () => {
    setSaving(true);
    setError(null);

    try {
      const originalIds = new Set(originalZones.map((z) => String(z.id)));
      const templateShapes = currentZones.filter((z) => !PATTERN_ZONE_TYPES.has(z.zone_type));
      const patternShapes = currentZones.filter((z) => PATTERN_ZONE_TYPES.has(z.zone_type));
      const origTemplateZones = originalZones.filter((z) => !PATTERN_ZONE_TYPES.has(z.zone_type));
      const origPatternZones = originalZones.filter((z) => PATTERN_ZONE_TYPES.has(z.zone_type));
      const minRequired = template ? (template.minZones ?? (template.key === "anti_theft" ? 2 : 1)) : 1;

      if (
        template &&
        (origTemplateZones.length > 0 || templateShapes.length > 0) &&
        templateShapes.length < minRequired
      ) {
        setError(
          `${template.name} requires at least ${minRequired} zone${minRequired === 1 ? "" : "s"}. Draw the missing zone${minRequired === 1 ? "" : "s"} before saving.`,
        );
        setSaving(false);
        return;
      }

      if (template && templateShapes.length >= minRequired) {
        const replaceRes = await zonesApi.replaceProfile(
          numProfileId,
          templateShapes.map((shape) => ({
            id: originalIds.has(shape.id) ? Number(shape.id) : undefined,
            name: shape.name,
            zone_type: shape.zone_type,
            polygon: shape.points,
            config: shape.config ?? null,
          })),
        );
        const pendingApproval =
          replaceRes.status === 202 ||
          isPendingApproval(replaceRes) ||
          (!Array.isArray(replaceRes.data) &&
            typeof replaceRes.data === "object" &&
            replaceRes.data !== null &&
            (replaceRes.data as { status?: string }).status === "pending");
        if (pendingApproval) {
          addToast("Zone coverage change submitted for dual-owner approval", "info");
          navigate(`/cameras/${cameraId}/profiles`);
          return;
        }
        // replaceProfile replaces all profile zones; recreate Early Warning zones via /api/zones.
        const failedPatterns: string[] = [];
        for (const pShape of patternShapes) {
          const fallbackConfig =
            pShape.zone_type === "pattern_exclusion"
              ? { patterns: [...PATTERN_KEYS] }
              : { dwell_s: 300 };
          try {
            await zonesApi.create({
              profile_id: numProfileId,
              camera_id: cameraId,
              name: pShape.name,
              zone_type: pShape.zone_type,
              polygon: pShape.points,
              config: pShape.config ?? fallbackConfig,
            });
          } catch {
            failedPatterns.push(pShape.name);
          }
        }
        if (failedPatterns.length > 0) {
          try {
            const { data: refreshed } = await zonesApi.list({ profile_id: numProfileId });
            setOriginalZones(refreshed);
          } catch {
            // Keep existing baseline; user can retry or reload.
          }
          setError(
            `Profile zones were saved, but failed to recreate ${failedPatterns.length} Early Warning zone${failedPatterns.length === 1 ? "" : "s"} (${failedPatterns.join(", ")}). Please retry saving.`,
          );
          setSaving(false);
          return;
        }
      } else {
        const keptPatternIds = new Set(
          patternShapes.filter((s) => originalIds.has(s.id)).map((s) => Number(s.id)),
        );
        for (const orig of origPatternZones) {
          if (!keptPatternIds.has(orig.id)) {
            await zonesApi.delete(orig.id);
          }
        }
        for (const pShape of patternShapes) {
          const fallbackConfig =
            pShape.zone_type === "pattern_exclusion"
              ? { patterns: [...PATTERN_KEYS] }
              : { dwell_s: 300 };
          if (originalIds.has(pShape.id)) {
            await zonesApi.update(Number(pShape.id), {
              name: pShape.name,
              polygon: pShape.points,
              config: pShape.config ?? fallbackConfig,
            });
          } else {
            await zonesApi.create({
              profile_id: numProfileId,
              camera_id: cameraId,
              name: pShape.name,
              zone_type: pShape.zone_type,
              polygon: pShape.points,
              config: pShape.config ?? fallbackConfig,
            });
          }
        }
      }

      navigate(`/cameras/${cameraId}/profiles`);
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } } };
      setError(e.response?.data?.detail || "Failed to save zones. Please try again.");
      setSaving(false);
    }
  }, [originalZones, currentZones, template, numProfileId, cameraId, navigate, addToast]);

  // ── Determine drawing tool ──
  const drawingTool: "rectangle" | "polygon" | "line" =
    zoneMode !== "template"
      ? polygonMode
        ? "polygon"
        : "rectangle"
      : template
        ? template.drawingTool === "line"
          ? "line"
          : polygonMode
            ? "polygon"
            : "rectangle"
        : "rectangle";

  // ── Active zone type (template zone types or Early Warning zone types) ──
  const templateZoneCount = currentZones.filter((z) => !PATTERN_ZONE_TYPES.has(z.zone_type)).length;
  const activeZoneType =
    zoneMode !== "template"
      ? zoneMode
      : template
        ? template.zoneTypes[
            Math.min(templateZoneCount, template.zoneTypes.length - 1)
          ] ?? template.zoneTypes[0] ?? "zone"
        : "zone";

  const parsedDwellSeconds = Number(dwellSecondsInput);
  const activeZoneConfig: Record<string, unknown> | null =
    zoneMode === "pattern_exclusion"
      ? { patterns: excludedPatterns.length > 0 ? excludedPatterns : [...PATTERN_KEYS] }
      : zoneMode === "pattern_dwell"
        ? {
            dwell_s: Math.max(
              10,
              Math.min(86400, Number.isFinite(parsedDwellSeconds) && parsedDwellSeconds > 0 ? parsedDwellSeconds : 300),
            ),
          }
        : null;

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
          role="alert"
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

      {/* Zone Type Selector (Profile template vs Early Warning exclusion / dwell) */}
      <div className="glass-card p-4 space-y-3">
        <div className="flex flex-wrap items-center gap-2" role="radiogroup" aria-label="Zone type to draw">
          <button
            type="button"
            role="radio"
            aria-checked={zoneMode === "template"}
            onClick={() => setZoneMode("template")}
            className={cn(
              "rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors",
              zoneMode === "template"
                ? "border-horizon-400/50 bg-horizon-500/15 text-horizon-300"
                : "border-slate-700 bg-slate-900/50 text-slate-300 hover:border-slate-600",
            )}
          >
            {template.name} zone
          </button>
          <button
            type="button"
            role="radio"
            aria-checked={zoneMode === "pattern_exclusion"}
            onClick={() => setZoneMode("pattern_exclusion")}
            className={cn(
              "rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors",
              zoneMode === "pattern_exclusion"
                ? "border-teal-400/50 bg-teal-500/15 text-teal-200"
                : "border-slate-700 bg-slate-900/50 text-slate-300 hover:border-slate-600",
            )}
          >
            Early Warning exclusion zone (pattern_exclusion)
          </button>
          <button
            type="button"
            role="radio"
            aria-checked={zoneMode === "pattern_dwell"}
            onClick={() => setZoneMode("pattern_dwell")}
            className={cn(
              "rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors",
              zoneMode === "pattern_dwell"
                ? "border-purple-400/50 bg-purple-500/15 text-purple-200"
                : "border-slate-700 bg-slate-900/50 text-slate-300 hover:border-slate-600",
            )}
          >
            Early Warning dwell zone (pattern_dwell)
          </button>
        </div>

        {zoneMode === "pattern_exclusion" && (
          <div className="space-y-2 border-t border-slate-800 pt-3">
            <p className="text-xs text-slate-300">
              Suppress selected Early Warning patterns inside this zone (for example seating, beds, gyms, or play areas):
            </p>
            <div className="flex flex-wrap gap-2">
              {PATTERN_KEYS.map((patKey) => {
                const checked = excludedPatterns.includes(patKey);
                return (
                  <label
                    key={patKey}
                    className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900/60 px-2.5 py-1 text-xs text-slate-200"
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={(e) => {
                        setExcludedPatterns((prev) =>
                          e.target.checked
                            ? [...prev, patKey]
                            : prev.length > 1
                              ? prev.filter((k) => k !== patKey)
                              : prev,
                        );
                      }}
                      className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-800 text-teal-400"
                    />
                    <span>{PATTERN_CATALOG[patKey].label}</span>
                  </label>
                );
              })}
            </div>
          </div>
        )}

        {zoneMode === "pattern_dwell" && (
          <div className="flex flex-wrap items-center gap-3 border-t border-slate-800 pt-3">
            <label htmlFor="pattern-dwell-seconds" className="text-xs text-slate-300">
              Dwell threshold (10–86400 seconds):
            </label>
            <input
              id="pattern-dwell-seconds"
              type="number"
              min={10}
              max={86400}
              value={dwellSecondsInput}
              onChange={(e) => setDwellSecondsInput(e.target.value)}
              className="input-field w-28 py-1 text-xs"
            />
          </div>
        )}
      </div>

      {/* Canvas */}
      <div
        className="rounded-xl overflow-hidden"
        style={{ border: "1px solid rgba(42, 53, 72, 0.4)" }}
      >
        <ZoneCanvas
          streamUrl={getStreamUrl(cameraId, streamTicket)}
          previewStreamUrl={getPreviewStreamUrl(cameraId, previewTicket)}
          drawingTool={drawingTool}
          existingZones={currentZones}
          zoneType={activeZoneType}
          zoneConfig={activeZoneConfig}
          onZonesChange={handleZonesChange}
        />
      </div>

      {currentZones.length > 0 && (
        <div className="glass-card p-4 space-y-2">
          <p className="section-label">Configured zones</p>
          <ul className="space-y-1.5">
            {currentZones.map((z) => (
              <li
                key={z.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-900/50 px-3 py-2 text-xs"
              >
                <div className="flex items-center gap-2.5">
                  <span
                    className="h-3 w-3 rounded-full shrink-0"
                    style={{ backgroundColor: z.color }}
                    aria-hidden="true"
                  />
                  <input
                    type="text"
                    value={z.name}
                    aria-label={`Name for ${z.zone_type} zone`}
                    onChange={(e) => {
                      const nextName = e.target.value;
                      setCurrentZones((prev) =>
                        prev.map((item) => (item.id === z.id ? { ...item, name: nextName } : item)),
                      );
                    }}
                    className="rounded border border-slate-700 bg-slate-950/60 px-2 py-1 text-xs text-slate-100"
                  />
                  <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-slate-300">
                    {z.zone_type}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    setCurrentZones((prev) => prev.filter((item) => item.id !== z.id));
                  }}
                  aria-label={`Remove ${z.name}`}
                  className="inline-flex items-center gap-1 rounded px-2 py-1 text-red-400 hover:bg-red-500/10"
                >
                  <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>Remove</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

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
          {(zoneMode !== "template" || template.drawingTool === "rectangle") && (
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
