import { useState, useCallback } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { ArrowLeft, ArrowRight, Check, Loader2, Pencil } from "lucide-react";
import { cn } from "@/lib/utils";
import ZoneCanvas, { type ZoneShape } from "@/components/ZoneCanvas";
import { useStreamTicket, getStreamUrl, getPreviewStreamUrl } from "@/hooks/useStreamTicket";
import { profiles, zones as zonesApi, type CameraProfile } from "@/lib/api";

// ── Template data (matches sentinel/profiles/templates.py) ──────────────────

interface Template {
  key: string;
  name: string;
  description: string;
  icon: string;
  tool: "rectangle" | "line";
  zoneTypes: string[];
  minZones: number;
  maxZones: number;
  instructions: string;
}

const TEMPLATES: Template[] = [
  { key: "foot_traffic", name: "Foot Traffic", description: "Count people entering and exiting through doorways.", icon: "\u{1F463}", tool: "line", zoneTypes: ["entry_line"], minZones: 1, maxZones: 4, instructions: "Tap two points across the doorway to create a counting line." },
  { key: "restricted_area", name: "Restricted Area", description: "Get alerted when anyone enters a restricted zone.", icon: "\u{1F6AB}", tool: "rectangle", zoneTypes: ["restricted"], minZones: 1, maxZones: 3, instructions: "Draw a rectangle over the restricted area." },
  { key: "merchandise_watch", name: "Merchandise Watch", description: "Monitor areas for loitering near high-value merchandise.", icon: "\u{1F3F7}\uFE0F", tool: "rectangle", zoneTypes: ["merchandise"], minZones: 1, maxZones: 5, instructions: "Outline the merchandise display area." },
  { key: "parking", name: "Parking", description: "Track parking spot occupancy in real time.", icon: "\u{1F17F}\uFE0F", tool: "rectangle", zoneTypes: ["parking_spot"], minZones: 1, maxZones: 50, instructions: "Draw a rectangle over each parking spot." },
  { key: "property_boundary", name: "Property Boundary", description: "Detect after-hours motion within your property.", icon: "\u{1F3E0}", tool: "rectangle", zoneTypes: ["property"], minZones: 1, maxZones: 2, instructions: "Outline the property boundary." },
  { key: "anti_theft", name: "Anti-Theft", description: "Alert when someone exits without passing through checkout.", icon: "\u{1F512}", tool: "rectangle", zoneTypes: ["checkout", "exit_zone"], minZones: 2, maxZones: 4, instructions: "First outline checkout, then each exit." },
  { key: "weapons_scan", name: "Weapons Scan", description: "Critical alert on weapon detection.", icon: "\u26A0\uFE0F", tool: "rectangle", zoneTypes: ["weapons_scan"], minZones: 1, maxZones: 3, instructions: "Draw a rectangle over the scan area." },
];

// ── Step indicator ───────────────────────────────────────────────────────────

function StepIndicator({ step }: { step: "template" | "drawing" | "review" }) {
  const steps = [
    { key: "template" as const, label: "Template" },
    { key: "drawing" as const, label: "Draw Zones" },
    { key: "review" as const, label: "Review" },
  ];
  const currentIdx = steps.findIndex((s) => s.key === step);

  return (
    <div className="flex items-center gap-2">
      {steps.map((s, idx) => (
        <div key={s.key} className="flex items-center gap-2">
          <div
            className={cn(
              "flex items-center gap-2 px-3 py-1.5 rounded-lg text-sm font-medium transition-all",
              idx <= currentIdx
                ? "text-horizon-400"
                : "text-slate-500",
            )}
            style={
              idx <= currentIdx
                ? {
                    background: "rgba(245, 158, 11, 0.08)",
                    boxShadow: "inset 0 0 0 1px rgba(245, 158, 11, 0.12)",
                  }
                : {
                    background: "rgba(42, 53, 72, 0.3)",
                    boxShadow: "inset 0 0 0 1px rgba(42, 53, 72, 0.4)",
                  }
            }
          >
            <span
              className={cn(
                "w-5 h-5 rounded-full text-xs flex items-center justify-center font-bold",
                idx < currentIdx
                  ? "bg-horizon-500 text-white"
                  : idx === currentIdx
                    ? "bg-horizon-500/20 text-horizon-400"
                    : "bg-slate-700 text-slate-500",
              )}
            >
              {idx < currentIdx ? <Check className="w-3 h-3" /> : idx + 1}
            </span>
            <span className="hidden sm:inline">{s.label}</span>
          </div>
          {idx < steps.length - 1 && (
            <div
              className={cn(
                "w-6 h-px",
                idx < currentIdx ? "bg-horizon-500/40" : "bg-slate-700",
              )}
            />
          )}
        </div>
      ))}
    </div>
  );
}

// ── Main component ───────────────────────────────────────────────────────────

export default function CameraSetup() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const cameraId = Number(id);
  const streamTicket = useStreamTicket();

  // Step tracking
  const [step, setStep] = useState<"template" | "drawing" | "review">("template");

  // Template selection
  const [selectedTemplate, setSelectedTemplate] = useState<Template | null>(null);
  const [profile, setProfile] = useState<CameraProfile | null>(null);
  const [creatingProfile, setCreatingProfile] = useState(false);

  // Zone drawing
  const [drawnZones, setDrawnZones] = useState<ZoneShape[]>([]);
  const [polygonMode, setPolygonMode] = useState(false);

  // Review
  const [zoneNames, setZoneNames] = useState<Record<string, string>>({});
  const [activating, setActivating] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // ── Template selection handler ──
  const handleTemplateSelect = useCallback(
    async (template: Template) => {
      setCreatingProfile(true);
      setError(null);
      try {
        const { data } = await profiles.create(cameraId, { template: template.key });
        setSelectedTemplate(template);
        setProfile(data);
        setStep("drawing");
      } catch (err: unknown) {
        const e = err as { response?: { data?: { detail?: string } } };
        setError(e.response?.data?.detail || "Failed to create profile. Please try again.");
      } finally {
        setCreatingProfile(false);
      }
    },
    [cameraId],
  );

  // ── Zone change handler ──
  const handleZonesChange = useCallback(
    (zones: ZoneShape[]) => {
      setDrawnZones(zones);
      // Initialize names for new zones
      setZoneNames((prev) => {
        const next = { ...prev };
        for (const z of zones) {
          if (!(z.id in next)) {
            next[z.id] = z.name;
          }
        }
        return next;
      });
    },
    [],
  );

  // ── Activate profile ──
  const handleActivate = useCallback(async () => {
    if (!profile || !selectedTemplate) return;
    setActivating(true);
    setError(null);
    try {
      // Create each zone via API
      for (const zone of drawnZones) {
        await zonesApi.create({
          profile_id: profile.id,
          name: zoneNames[zone.id] || zone.name,
          zone_type: zone.zone_type,
          polygon: zone.points,
        });
      }
      // Activate the profile
      await profiles.activate(profile.id);
      navigate("/live");
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } } };
      setError(e.response?.data?.detail || "Failed to activate profile. Please try again.");
      setActivating(false);
    }
  }, [profile, selectedTemplate, drawnZones, zoneNames, navigate]);

  // Determine the drawing tool
  const activeTool: "rectangle" | "polygon" | "line" =
    selectedTemplate?.tool === "line"
      ? "line"
      : polygonMode
        ? "polygon"
        : "rectangle";

  // Active zone type (rotate through zoneTypes based on drawn count)
  const activeZoneType = selectedTemplate
    ? selectedTemplate.zoneTypes[
        Math.min(drawnZones.length, selectedTemplate.zoneTypes.length - 1)
      ] ?? selectedTemplate.zoneTypes[0] ?? "zone"
    : "zone";

  return (
    <div className="space-y-6 animate-fade-in max-w-5xl">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-display font-bold text-white">
            Camera Setup
          </h1>
          <p className="text-sm text-slate-400 mt-1">
            Camera {cameraId} &mdash; Configure detection zones
          </p>
        </div>
        <StepIndicator step={step} />
      </div>

      {/* Error banner */}
      {error && (
        <div
          className="rounded-lg px-4 py-3 text-sm text-red-400 animate-slide-in-up"
          style={{
            background: "rgba(239, 68, 68, 0.08)",
            border: "1px solid rgba(239, 68, 68, 0.15)",
          }}
        >
          {error}
        </div>
      )}

      {/* ── Step 1: Template Selection ── */}
      {step === "template" && (
        <div className="space-y-4">
          <p className="text-sm text-slate-400">
            Choose a detection template to get started. Each template configures the AI pipeline for a specific use case.
          </p>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            {TEMPLATES.map((template) => (
              <button
                key={template.key}
                onClick={() => handleTemplateSelect(template)}
                disabled={creatingProfile}
                className={cn(
                  "rounded-xl p-5 text-left transition-all duration-200 group",
                  "hover:scale-[1.01]",
                  creatingProfile && "opacity-50 cursor-not-allowed",
                )}
                style={{
                  background: "rgba(15, 22, 35, 0.6)",
                  border: "1px solid rgba(42, 53, 72, 0.4)",
                }}
                onMouseEnter={(e) => {
                  if (!creatingProfile) {
                    e.currentTarget.style.borderColor = "rgba(245, 158, 11, 0.3)";
                    e.currentTarget.style.background = "rgba(15, 22, 35, 0.8)";
                  }
                }}
                onMouseLeave={(e) => {
                  e.currentTarget.style.borderColor = "rgba(42, 53, 72, 0.4)";
                  e.currentTarget.style.background = "rgba(15, 22, 35, 0.6)";
                }}
              >
                <div className="flex items-start gap-4">
                  <span className="text-3xl flex-shrink-0 mt-0.5">{template.icon}</span>
                  <div className="min-w-0">
                    <h3 className="text-base font-semibold text-slate-200 group-hover:text-horizon-400 transition-colors">
                      {template.name}
                    </h3>
                    <p className="text-sm text-slate-400 mt-1">{template.description}</p>
                    <div className="flex items-center gap-3 mt-3 text-xs text-slate-500">
                      <span className="px-2 py-0.5 rounded-md" style={{ background: "rgba(42, 53, 72, 0.5)" }}>
                        {template.tool === "line" ? "Line tool" : "Rectangle tool"}
                      </span>
                      <span>
                        {template.minZones === template.maxZones
                          ? `${template.minZones} zone${template.minZones > 1 ? "s" : ""}`
                          : `${template.minZones}\u2013${template.maxZones} zones`}
                      </span>
                    </div>
                  </div>
                </div>
              </button>
            ))}
          </div>

          {creatingProfile && (
            <div className="flex items-center justify-center gap-2 text-sm text-slate-400 py-4">
              <Loader2 className="w-4 h-4 animate-spin" />
              Creating profile...
            </div>
          )}
        </div>
      )}

      {/* ── Step 2: Zone Drawing ── */}
      {step === "drawing" && selectedTemplate && (
        <div className="space-y-4">
          {/* Instructions */}
          <div
            className="rounded-lg px-4 py-3 flex items-start gap-3"
            style={{
              background: "rgba(245, 158, 11, 0.04)",
              border: "1px solid rgba(245, 158, 11, 0.1)",
            }}
          >
            <span className="text-xl flex-shrink-0">{selectedTemplate.icon}</span>
            <div>
              <p className="text-sm font-medium text-horizon-300">
                {selectedTemplate.name}
              </p>
              <p className="text-sm text-slate-400 mt-0.5">
                {selectedTemplate.instructions}
              </p>
            </div>
          </div>

          {/* Canvas */}
          <div
            className="rounded-xl overflow-hidden"
            style={{ border: "1px solid rgba(42, 53, 72, 0.4)" }}
          >
            <ZoneCanvas
              streamUrl={getStreamUrl(cameraId, streamTicket)}
              previewStreamUrl={getPreviewStreamUrl(cameraId, streamTicket)}
              drawingTool={activeTool}
              zoneType={activeZoneType}
              onZonesChange={handleZonesChange}
            />
          </div>

          {/* Zone count + controls */}
          <div className="flex items-center justify-between flex-wrap gap-3">
            <div className="flex items-center gap-4">
              <p className="text-sm text-slate-400">
                <span className="text-slate-200 font-medium">{drawnZones.length}</span>
                {" "}of{" "}
                <span className="text-slate-200 font-medium">{selectedTemplate.maxZones}</span>
                {" "}zones
                <span className="text-slate-500 ml-1">
                  (minimum {selectedTemplate.minZones} required)
                </span>
              </p>

              {/* Polygon mode toggle (only for rectangle templates) */}
              {selectedTemplate.tool === "rectangle" && (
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
                onClick={() => {
                  setStep("template");
                  setSelectedTemplate(null);
                  setProfile(null);
                  setDrawnZones([]);
                  setZoneNames({});
                  setPolygonMode(false);
                  setError(null);
                }}
                className="btn-ghost text-xs py-2 flex items-center gap-1.5"
              >
                <ArrowLeft className="w-3.5 h-3.5" />
                Back
              </button>
              <button
                onClick={() => setStep("review")}
                disabled={drawnZones.length < selectedTemplate.minZones}
                className={cn(
                  "text-xs py-2 flex items-center gap-1.5",
                  drawnZones.length >= selectedTemplate.minZones
                    ? "btn-primary"
                    : "btn-ghost opacity-50 cursor-not-allowed",
                )}
              >
                Continue
                <ArrowRight className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ── Step 3: Review & Activate ── */}
      {step === "review" && selectedTemplate && profile && (
        <div className="space-y-4">
          <div
            className="rounded-xl p-5"
            style={{
              background: "rgba(15, 22, 35, 0.6)",
              border: "1px solid rgba(42, 53, 72, 0.4)",
            }}
          >
            <div className="flex items-center gap-3 mb-4">
              <span className="text-2xl">{selectedTemplate.icon}</span>
              <div>
                <h3 className="text-base font-semibold text-slate-200">
                  {selectedTemplate.name}
                </h3>
                <p className="text-xs text-slate-500">
                  {drawnZones.length} zone{drawnZones.length !== 1 ? "s" : ""} configured
                </p>
              </div>
            </div>

            <div className="space-y-2">
              {drawnZones.map((zone) => (
                <div
                  key={zone.id}
                  className="rounded-lg p-3 flex items-center gap-3"
                  style={{
                    background: "rgba(12, 17, 29, 0.5)",
                    border: "1px solid rgba(42, 53, 72, 0.4)",
                  }}
                >
                  {/* Color indicator */}
                  <div
                    className="w-3 h-3 rounded-full flex-shrink-0"
                    style={{ backgroundColor: zone.color }}
                  />

                  {/* Editable name */}
                  <div className="flex-1 flex items-center gap-2 min-w-0">
                    <Pencil className="w-3 h-3 text-slate-600 flex-shrink-0" />
                    <input
                      type="text"
                      value={zoneNames[zone.id] ?? zone.name}
                      onChange={(e) =>
                        setZoneNames((prev) => ({ ...prev, [zone.id]: e.target.value }))
                      }
                      className="bg-transparent border-none text-sm text-slate-200 font-medium focus:outline-none focus:text-white w-full"
                      placeholder="Zone name"
                    />
                  </div>

                  {/* Zone type badge */}
                  <span
                    className="text-xs px-2 py-0.5 rounded-md text-slate-400 flex-shrink-0"
                    style={{ background: "rgba(42, 53, 72, 0.5)" }}
                  >
                    {zone.zone_type}
                  </span>

                  {/* Point count */}
                  <span className="text-xs text-slate-600 flex-shrink-0">
                    {zone.points.length} pts
                  </span>
                </div>
              ))}
            </div>
          </div>

          {/* Actions */}
          <div className="flex items-center justify-between">
            <button
              onClick={() => setStep("drawing")}
              className="btn-ghost text-xs py-2 flex items-center gap-1.5"
            >
              <ArrowLeft className="w-3.5 h-3.5" />
              Back
            </button>
            <button
              onClick={handleActivate}
              disabled={activating}
              className="btn-primary text-xs py-2.5 flex items-center gap-1.5"
            >
              {activating ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Check className="w-3.5 h-3.5" />
              )}
              Activate Profile
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
