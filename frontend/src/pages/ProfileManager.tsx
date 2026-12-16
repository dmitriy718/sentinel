import { useEffect, useState, useCallback } from "react";
import { useParams, useNavigate, Link } from "react-router-dom";
import {
  ArrowLeft,
  Plus,
  Loader2,
  Trash2,
  Pencil,
  ToggleRight,
  Layers,
  AlertTriangle,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { Card, CardContent } from "@/components/ui/Card";
import { Badge } from "@/components/ui/Badge";
import { PROFILE_TEMPLATES_META, PROFILE_TEMPLATE_NAMES } from "@/lib/patterns";
import { profiles, type CameraProfile } from "@/lib/api";

// ── Template display names & icons (all 11 templates) ───────────────────────

const TEMPLATE_NAMES: Record<string, string> = PROFILE_TEMPLATE_NAMES;

// ── Confirmation Dialog ─────────────────────────────────────────────────────

function ConfirmDialog({
  title,
  message,
  confirmLabel,
  confirmVariant = "danger",
  onConfirm,
  onCancel,
}: {
  title: string;
  message: string;
  confirmLabel: string;
  confirmVariant?: "danger" | "primary";
  onConfirm: () => void;
  onCancel: () => void;
}) {
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onCancel();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onCancel]);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 animate-fade-in"
      onClick={onCancel}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="profile-confirm-dialog-title"
        onClick={(e) => e.stopPropagation()}
        className="rounded-xl p-6 max-w-sm w-full mx-4 animate-slide-in-up"
        style={{
          background: "rgba(15, 22, 35, 0.95)",
          border: "1px solid rgba(42, 53, 72, 0.6)",
        }}
      >
        <div className="flex items-start gap-3 mb-4">
          <AlertTriangle
            aria-hidden="true"
            className={cn(
              "w-5 h-5 flex-shrink-0 mt-0.5",
              confirmVariant === "danger" ? "text-red-400" : "text-horizon-400",
            )}
          />
          <div>
            <h3 id="profile-confirm-dialog-title" className="text-sm font-semibold text-slate-200">
              {title}
            </h3>
            <p className="text-sm text-slate-400 mt-1">{message}</p>
          </div>
        </div>
        <div className="flex items-center justify-end gap-2">
          <button type="button" onClick={onCancel} className="btn-ghost text-xs py-2">
            Cancel
          </button>
          <button
            type="button"
            onClick={onConfirm}
            className={cn(
              "text-xs py-2 px-4 rounded-lg font-medium transition-colors",
              confirmVariant === "danger"
                ? "bg-red-500/20 text-red-400 hover:bg-red-500/30 border border-red-500/20"
                : "btn-primary",
            )}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

// ── Main Component ──────────────────────────────────────────────────────────

export default function ProfileManager() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const cameraId = Number(id);

  const [profileList, setProfileList] = useState<CameraProfile[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [actionLoading, setActionLoading] = useState<number | null>(null);

  // Confirmation dialog state
  const [confirmAction, setConfirmAction] = useState<{
    type: "switch" | "delete";
    profileId: number;
    profileName: string;
  } | null>(null);

  // ── Fetch profiles ──
  const fetchProfiles = useCallback(async () => {
    try {
      const { data } = await profiles.list(cameraId);
      setProfileList(data);
      setError(null);
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } } };
      setError(
        e.response?.data?.detail || "Failed to load profiles. Please try again.",
      );
    } finally {
      setLoading(false);
    }
  }, [cameraId]);

  useEffect(() => {
    // Initial remote data hydration belongs to this route lifecycle.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    fetchProfiles();
  }, [fetchProfiles]);

  // ── Switch (activate) profile ──
  const handleSwitch = useCallback(
    async (profileId: number) => {
      setActionLoading(profileId);
      setConfirmAction(null);
      try {
        await profiles.activate(profileId);
        await fetchProfiles();
      } catch (err: unknown) {
        const e = err as { response?: { data?: { detail?: string } } };
        setError(e.response?.data?.detail || "Failed to switch profile.");
      } finally {
        setActionLoading(null);
      }
    },
    [fetchProfiles],
  );

  // ── Delete profile ──
  const handleDelete = useCallback(
    async (profileId: number) => {
      setActionLoading(profileId);
      setConfirmAction(null);
      try {
        await profiles.delete(profileId);
        await fetchProfiles();
      } catch (err: unknown) {
        const e = err as { response?: { data?: { detail?: string } } };
        setError(e.response?.data?.detail || "Failed to delete profile.");
      } finally {
        setActionLoading(null);
      }
    },
    [fetchProfiles],
  );

  // ── Format date ──
  const formatDate = (dateStr: string) => {
    const d = new Date(dateStr);
    return d.toLocaleDateString(undefined, {
      month: "short",
      day: "numeric",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  };

  // ── Loading state ──
  if (loading) {
    return (
      <div className="space-y-6 animate-fade-in max-w-5xl">
        <div>
          <h1 className="text-2xl font-display font-bold text-white">
            Profiles
          </h1>
          <p className="text-sm text-slate-400 mt-1">Camera {cameraId}</p>
        </div>
        <div className="flex items-center justify-center py-20">
          <Loader2 className="w-6 h-6 animate-spin text-slate-500" />
          <span className="ml-3 text-slate-500">Loading profiles...</span>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-6 animate-fade-in max-w-5xl">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-display font-bold text-white">
            Profiles
          </h1>
          <p className="text-sm text-slate-400 mt-1">
            Camera {cameraId} &mdash; Manage detection profiles
          </p>
        </div>
        <button
          onClick={() => navigate(`/cameras/${cameraId}/setup`)}
          className="btn-primary text-xs flex items-center gap-1.5 py-2"
        >
          <Plus className="w-3.5 h-3.5" /> New Profile
        </button>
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

      {/* Profile list */}
      {profileList.length === 0 ? (
        <Card variant="glass">
          <CardContent>
            <div className="text-center py-10">
              <Layers className="w-10 h-10 text-slate-700 mx-auto mb-3" />
              <p className="text-slate-400 font-medium">No profiles yet</p>
              <p className="text-slate-500 text-xs mt-1">
                Click &ldquo;New Profile&rdquo; to create your first detection profile
              </p>
            </div>
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-3">
          {profileList.map((profile) => {
            const isActive = profile.is_active;
            const isLoading = actionLoading === profile.id;
            const canDelete = profileList.length > 1;

            return (
              <Card
                key={profile.id}
                variant="glass"
                className={cn(isActive && "glow-amber")}
                style={
                  isActive
                    ? {
                        borderColor: "rgba(34, 197, 94, 0.3)",
                        boxShadow: "0 0 0 1px rgba(34, 197, 94, 0.1)",
                      }
                    : undefined
                }
              >
                <div className="px-5 py-4 flex items-center justify-between gap-4">
                  {/* Profile info */}
                  <div className="flex items-center gap-4 min-w-0 flex-1">
                    <div
                      className={cn(
                        "w-2 h-10 rounded-full flex-shrink-0",
                        isActive ? "bg-emerald-500" : "bg-slate-700",
                      )}
                    />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="text-sm font-semibold text-slate-200">
                          {profile.name}
                        </span>
                        {isActive && (
                          <Badge variant="success">Active</Badge>
                        )}
                      </div>
                      <div className="flex items-center gap-3 mt-1 text-xs text-slate-500">
                        <span
                          className="px-2 py-0.5 rounded-md inline-flex items-center gap-1"
                          style={{ background: "rgba(42, 53, 72, 0.5)" }}
                        >
                          {PROFILE_TEMPLATES_META[profile.template]?.icon && (
                            <span aria-hidden="true">
                              {PROFILE_TEMPLATES_META[profile.template].icon}
                            </span>
                          )}
                          <span>{TEMPLATE_NAMES[profile.template] || profile.template}</span>
                        </span>
                        <span>
                          {profile.zone_count} zone
                          {profile.zone_count !== 1 ? "s" : ""}
                        </span>
                        <span className="hidden sm:inline">
                          Updated {formatDate(profile.updated_at)}
                        </span>
                      </div>
                    </div>
                  </div>

                  {/* Actions */}
                  <div className="flex items-center gap-2 flex-shrink-0">
                    {!isActive && (
                      <button
                        onClick={() =>
                          setConfirmAction({
                            type: "switch",
                            profileId: profile.id,
                            profileName: profile.name,
                          })
                        }
                        disabled={isLoading}
                        className="btn-ghost text-xs py-1.5 px-3 flex items-center gap-1.5"
                        title="Switch to this profile"
                      >
                        {isLoading ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <ToggleRight className="w-3.5 h-3.5" />
                        )}
                        <span className="hidden sm:inline">Switch</span>
                      </button>
                    )}

                    <button
                      onClick={() =>
                        navigate(
                          `/cameras/${cameraId}/profiles/${profile.id}/edit`,
                        )
                      }
                      disabled={isLoading}
                      className="btn-ghost text-xs py-1.5 px-3 flex items-center gap-1.5"
                      title="Edit zones"
                    >
                      <Pencil className="w-3.5 h-3.5" />
                      <span className="hidden sm:inline">Edit</span>
                    </button>

                    <button
                      onClick={() =>
                        setConfirmAction({
                          type: "delete",
                          profileId: profile.id,
                          profileName: profile.name,
                        })
                      }
                      disabled={isLoading || !canDelete}
                      className={cn(
                        "text-xs py-1.5 px-3 flex items-center gap-1.5 rounded-lg transition-colors",
                        canDelete
                          ? "text-red-400 hover:bg-red-500/10"
                          : "text-slate-600 cursor-not-allowed",
                      )}
                      title={
                        canDelete
                          ? "Delete profile"
                          : "Cannot delete the only profile"
                      }
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                      <span className="hidden sm:inline">Delete</span>
                    </button>
                  </div>
                </div>
              </Card>
            );
          })}
        </div>
      )}

      {/* Back link */}
      <Link
        to="/settings"
        className="btn-ghost text-xs py-2 inline-flex items-center gap-1.5"
      >
        <ArrowLeft className="w-3.5 h-3.5" />
        Back to Settings
      </Link>

      {/* Confirmation dialog */}
      {confirmAction?.type === "switch" && (
        <ConfirmDialog
          title="Switch Active Profile"
          message={`Switch to "${confirmAction.profileName}"? The current active profile will be deactivated and the detection pipeline will reload.`}
          confirmLabel="Switch Profile"
          confirmVariant="primary"
          onConfirm={() => handleSwitch(confirmAction.profileId)}
          onCancel={() => setConfirmAction(null)}
        />
      )}

      {confirmAction?.type === "delete" && (
        <ConfirmDialog
          title="Delete Profile"
          message={`Permanently delete "${confirmAction.profileName}" and all its zones? This cannot be undone.`}
          confirmLabel="Delete"
          confirmVariant="danger"
          onConfirm={() => handleDelete(confirmAction.profileId)}
          onCancel={() => setConfirmAction(null)}
        />
      )}
    </div>
  );
}
