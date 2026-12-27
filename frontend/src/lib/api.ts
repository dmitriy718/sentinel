import axios from 'axios';

const api = axios.create({
  baseURL: '/api',
  withCredentials: true,
});

export function purgeLegacyLocalStorageTokens(): void {
  if (typeof window === 'undefined') return;
  try {
    localStorage.removeItem('token');
    localStorage.removeItem('refresh_token');
  } catch {
    // Ignore storage access errors in restricted contexts
  }
}

purgeLegacyLocalStorageTokens();

let isRefreshing = false;
let pendingRequests: Array<{
  resolve: () => void;
  reject: (error: unknown) => void;
}> = [];

function processQueue(error: unknown) {
  pendingRequests.forEach(({ resolve, reject }) => {
    if (error) {
      reject(error);
    } else {
      resolve();
    }
  });
  pendingRequests = [];
}

export const FOOTAGE_CHANGE_EVENT = 'sentinel:footage-change-pending';
export const SETUP_DISMISSED_EVENT = 'sentinel:setup-dismissed';

api.interceptors.response.use(
  (response) => {
    // Endpoints that change footage or recording coverage answer 202 with a
    // change request when owner approval is still needed.
    if (response.status === 202 && response.data?.change_request) {
      window.dispatchEvent(new CustomEvent(FOOTAGE_CHANGE_EVENT, { detail: response.data }));
    }
    return response;
  },
  async (error) => {
    const originalRequest = error.config;

    if (
      error.response?.status === 403
      && error.response?.data?.detail?.code === 'password_change_required'
      && window.location.pathname !== '/change-password'
    ) {
      window.location.href = '/change-password';
      return Promise.reject(error);
    }

    if (error.response?.status === 401) {
      const url = originalRequest?.url || '';
      const isAuthEndpoint =
        url.includes('/auth/login') ||
        url.includes('/auth/refresh') ||
        url.includes('/auth/logout');

      // For auth endpoints, simply reject without attempting refresh or redirect
      if (isAuthEndpoint) {
        return Promise.reject(error);
      }

      // Don't attempt refresh if already retried
      const canRefresh = originalRequest && !originalRequest._retry;
      if (canRefresh) {
        if (isRefreshing) {
          // Queue this request until the refresh completes
          return new Promise((resolve, reject) => {
            pendingRequests.push({
              resolve: () => {
                resolve(api(originalRequest));
              },
              reject,
            });
          });
        }

        originalRequest._retry = true;
        isRefreshing = true;

        try {
          await axios.post<LoginResponse>(
            '/api/auth/refresh',
            {},
            { withCredentials: true },
          );
          purgeLegacyLocalStorageTokens();
          processQueue(null);
          return api(originalRequest);
        } catch (refreshError) {
          processQueue(refreshError);
          purgeLegacyLocalStorageTokens();
          if (window.location.pathname !== '/login') {
            window.location.href = '/login';
          }
          return Promise.reject(refreshError);
        } finally {
          isRefreshing = false;
        }
      }

      if (window.location.pathname !== '/login') {
        window.location.href = '/login';
      }
    }
    return Promise.reject(error);
  }
);

export interface LoginResponse {
  access_token?: string;
  refresh_token?: string;
  password_change_required: boolean;
}

export interface AuthenticatedUser {
  id: number;
  email: string;
  role: string;
  tenant_id: number;
  is_active: boolean;
  is_platform_admin: boolean;
  password_change_required: boolean;
}

export interface Alert {
  id: number;
  camera_id: number | null;
  zone_id: number | null;
  alert_type: string;
  severity: string;
  confidence: number;
  status: string;
  created_at: string;
  thumbnail_path: string | null;
  clip_path?: string | null;
  clip_duration?: number | null;
}

export interface Camera {
  id: number;
  name: string;
  source_type: string;
  source_uri: string;
  resolution: string;
  fps: number;
  is_enabled: boolean;
  is_online: boolean;
}

export interface SystemHealth {
  cpu_percent: number;
  memory_percent: number;
  memory_used_mb: number;
  disk_percent: number;
  disk_used_gb: number;
  gpu_temp_c: number | null;
  cpu_temp_c: number | null;
  uptime_seconds: number;
  safe_mode: boolean;
}

export interface EvidenceReceipt {
  alert_id: number;
  clip_id: number;
  algorithm: string;
  recorded_sha256: string | null;
  observed_sha256: string;
  verified: boolean;
  size_bytes: number;
  finalized_at: string | null;
  checked_at: string;
}

export interface SystemInfo {
  version: string;
  hardware_profile: string;
  cpu: string;
  gpu: string | null;
  memory_gb: number;
  operating_system: string;
  architecture?: string;
  gpu_memory_mb?: number | null;
  device_model?: string | null;
}

export interface ParkingSummary {
  total_spots: number;
  occupied: number;
  available: number;
  verified: number;
  unverified: number;
}

export interface NotificationPrefs {
  email?: ChannelConfig;
  telegram?: ChannelConfig;
  sms?: ChannelConfig;
  whatsapp?: ChannelConfig;
}

export interface ChannelConfig {
  enabled?: boolean;
  hourly_budget?: number;
  // Email
  to_email?: string;
  smtp_host?: string;
  smtp_port?: number;
  smtp_user?: string;
  smtp_password?: string;
  // Telegram
  bot_token?: string;
  chat_id?: string;
  // Twilio (SMS/WhatsApp)
  account_sid?: string;
  auth_token?: string;
  from_number?: string;
  to_number?: string;
}

export interface SystemConfig {
  confidence_threshold: number;
  retention_days: number;
  clip_saving: boolean;
  detect_all: boolean;
  model_name: string;
  precision: string;
  input_size: number;
  resource_mode: 'efficiency' | 'balanced' | 'detail';
  subscription_tier: string;
  storage_quota_gb: number;
  tenant_name: string;
  can_manage_appliance: boolean;
  timezone: string;
}

export interface AccountInfo {
  tenant_name: string;
  subscription_tier: string;
  storage_quota_gb: number;
  user_email: string;
  user_role: string;
  support_contact: string;
  support_phone: string;
}

export const auth = {
  login: async (email: string, password: string) => {
    const res = await api.post<LoginResponse>('/auth/login', { email, password });
    purgeLegacyLocalStorageTokens();
    return res;
  },
  refresh: async () => {
    const res = await api.post<LoginResponse>('/auth/refresh', {});
    purgeLegacyLocalStorageTokens();
    return res;
  },
  logout: async () => {
    try {
      return await api.post('/auth/logout', {});
    } finally {
      purgeLegacyLocalStorageTokens();
    }
  },
  me: () => api.get<AuthenticatedUser>('/auth/me'),
};

export interface DetectedDevice {
  path: string;
  name: string;
  source_type: string;
  resolution: string;
  fps: number;
  in_use: boolean;
}

export interface CameraCommissioning {
  camera_id: number;
  status: 'ready' | 'waiting' | 'attention';
  checks: Array<{
    key: string;
    passed: boolean;
    detail: string;
    action: string | null;
  }>;
}

export const cameras = {
  list: () => api.get<Camera[]>('/cameras'),
  create: (data: {
    name: string;
    source_type: string;
    source_uri: string;
    resolution?: string;
    fps?: number;
  }) =>
    api.post<Camera>('/cameras', data),
  delete: (cameraId: number) => api.delete(`/cameras/${cameraId}`),
  detect: () => api.get<DetectedDevice[]>('/cameras/detect'),
  commissioning: (cameraId: number) =>
    api.get<CameraCommissioning>(`/cameras/${cameraId}/commissioning`),
};

export interface BridgeStream {
  path: string;
  ready: boolean;
  tracks: string[];
}

export interface BridgeCredentials {
  host: string;
  username: string;
  password: string;
}

export const cameraBridge = {
  scriptUrl: '/api/camera-bridge/script',
  discover: (creds: BridgeCredentials) =>
    api.post<{ host: string; address: string; streams: BridgeStream[] }>('/camera-bridge/discover', creds),
  add: (creds: BridgeCredentials, cameras: Array<{ path: string; name: string }>) =>
    api.post<{ created: Array<{ id: number; name: string; path: string }> }>('/camera-bridge/add', {
      ...creds,
      cameras,
    }),
};

export type TraceStage = 'system' | 'detect' | 'track' | 'rule' | 'alert' | 'face' | 'pattern';

export interface TraceEntry {
  id: string;
  ts: string | null;
  stage: TraceStage;
  message: string;
  data: Record<string, unknown> | null;
}

export interface TraceResponse {
  camera_id: number;
  entries: TraceEntry[];
  cursor: string | null;
  inference: { state: string; device: string | null };
  models: Array<{ stage: TraceStage; name: string; available: boolean }>;
}

export const inferenceTrace = {
  get: (cameraId: number, after?: string | null, mode?: LiveMode) =>
    api.get<TraceResponse>(`/inference/trace/${cameraId}`, {
      params: { ...(after ? { after } : {}), ...(mode ? { mode } : {}) },
    }),
};

export type LiveMode = 'guard' | 'analyst' | 'cinematic';

export interface LivePreferences {
  mode: LiveMode;
  allowed_modes: LiveMode[];
  role: string;
  names_visible: boolean;
}

export const live = {
  preferences: () => api.get<LivePreferences>('/live/preferences'),
  setMode: (mode: LiveMode) => api.put<LivePreferences>('/live/preferences', { mode }),
};

export interface OnboardingStatus {
  is_completed: boolean;
  current_step: number;
  completed_steps: number[];
  step_data: Record<string, unknown>;
}

export const onboarding = {
  status: () => api.get<OnboardingStatus>('/onboarding/status'),
  saveStep: (step: number, data: Record<string, unknown>) => api.post(`/onboarding/step/${step}`, { data }),
  complete: () => api.post('/onboarding/complete'),
};

export const alerts = {
  list: (params?: {
    camera_id?: number;
    severity?: string;
    alert_type?: string;
    limit?: number;
  }) =>
    api.get<Alert[]>('/alerts', { params }),
  get: (id: number) => api.get<Alert>(`/alerts/${id}`),
  updateStatus: (id: number, status: string) =>
    api.patch(`/alerts/${id}/status`, null, { params: { new_status: status } }),
  receipt: (id: number) => api.get<EvidenceReceipt>(`/alerts/${id}/receipt`),
  exportCsv: (params?: { format?: 'csv'; start?: string; end?: string }) =>
    api.get<Blob>('/alerts/export', {
      params: { format: 'csv', ...params },
      responseType: 'blob',
    }),
};

export interface DetectionSearchParams {
  alert_type?: string;
  camera_id?: number;
  date_from?: string;
  date_to?: string;
  min_confidence?: number;
  severity?: string;
  limit?: number;
  offset?: number;
}

export const detectionSearch = {
  list: (params: DetectionSearchParams) =>
    api.get<Alert[]>('/search', { params }),
};

export const analytics = {
  peopleCount: () => api.get('/analytics/people-count'),
  alertSummary: (days?: number) =>
    api.get('/analytics/alert-summary', { params: { days } }),
  dashboardSummary: () => api.get<{
    alerts_today: number;
    unreviewed_alerts: number;
    critical_alerts_today: number;
  }>('/analytics/dashboard-summary'),
  activityHeatmap: () => api.get<{
    days: string[];
    hours: number[];
    counts: number[][];
  }>('/analytics/activity-heatmap'),
};

export const parking = {
  status: () => api.get('/parking/status'),
  summary: () => api.get<ParkingSummary>('/parking/summary'),
};

export const systemApi = {
  health: () => api.get<SystemHealth>('/system/health'),
  info: () => api.get<SystemInfo>('/system/info'),
  capabilities: () => api.get<CapabilityManifest>('/system/capabilities'),
  modelRecommendation: () => api.get<ModelRecommendationResponse>('/system/model-recommendation'),
  applyModelRecommendation: () =>
    api.post<{
      status: string;
      model: string;
      restart_requested: boolean;
      recommendation: ModelRecommendation;
    }>('/system/model-recommendation/apply'),
  readiness: () => api.get<{
    ready: boolean;
    architecture: string;
    resource_mode: string;
    checks: Array<{ key: string; ready: boolean; detail: string; action: string | null }>;
  }>('/system/readiness'),
  continuity: () => api.get<{
    alert_stream: { pending: number | null; dead_letter: number | null; reachable: boolean };
    notifications_pending: number;
    webhooks_pending: number;
    webhooks_failed: number;
    data_loss_detected: boolean;
  }>('/system/continuity'),
  commissioningReportUrl: '/api/system/commissioning-report',
  supportBundleUrl: '/api/system/support-bundle',
};

export interface ProductCapability {
  key: string;
  available: boolean;
  ready: boolean;
  label: string;
  reason: string | null;
}

export interface CapabilityManifest {
  architecture: string;
  model: string;
  precision: string;
  model_ready: boolean;
  capabilities: ProductCapability[];
  profile_templates: string[];
  profile_template_statuses?: Record<string, ProfileTemplateAvailability>;
}

export type ProfileTemplateStatus =
  | 'ready'
  | 'upgrade_available'
  | 'hardware_limited'
  | 'module_required';

export interface ProfileTemplateAvailability {
  status: ProfileTemplateStatus;
  enabled: boolean;
  required_capability: string | null;
  requirement: string | null;
  minimum_accelerator_memory_mb: number | null;
  detail: string;
}

export interface DetectorOption {
  name: string;
  label: string;
  rank: number;
  parameters_millions: number;
  artifact_size_bytes: number;
  installed: boolean;
}

export interface ModelRecommendation extends DetectorOption {
  precision: string;
  input_size: number;
  resource_mode: SystemConfig['resource_mode'];
  camera_count: number;
  rationale: string[];
  active: boolean;
}

export interface ModelRecommendationResponse {
  hardware: {
    architecture: string;
    system_memory_gb: number;
    gpu_name: string | null;
    gpu_memory_mb: number | null;
    device_model: string | null;
  };
  current: {
    model: string;
    precision: string;
    input_size: number;
    resource_mode: string;
    provisioned: boolean;
  };
  recommendation: ModelRecommendation;
  available_detectors: DetectorOption[];
}

export interface StreamConfig {
  live_transport: 'websocket' | 'whep_with_ws_fallback';
  live_path: string;
  whep_enabled: boolean;
  whep_path: string | null;
  whep_ice_servers: string[];
  max_viewers_per_camera: number;
  max_sockets_per_user: number;
  max_fps: number;
  session_max_hours: number;
}

export const stream = {
  getConfig: () => api.get<StreamConfig>('/stream/config'),
  getTicket: (cameraId: number, purpose: 'stream' | 'preview' | 'live' | 'whep' = 'stream') =>
    api.post<{ ticket: string; expires_in: number }>(
      '/stream/ticket',
      { camera_id: cameraId, purpose },
    ),
};

export function getStreamConfig() {
  return stream.getConfig();
}

export interface PasswordValidation {
  valid: boolean;
  min_length: boolean;
  within_max_bytes: boolean;
  has_uppercase: boolean;
  has_lowercase: boolean;
  has_number: boolean;
  has_symbol: boolean;
  has_no_whitespace: boolean;
  min_characters: number;
  max_utf8_bytes: number;
}

export interface NotificationTypePrefs {
  alert_critical: boolean;
  alert_high: boolean;
  alert_medium: boolean;
  alert_low: boolean;
  alert_info: boolean;
  camera_online: boolean;
  camera_offline: boolean;
  system_error: boolean;
  system_warning: boolean;
  disk_space_low: boolean;
  gpu_temp_high: boolean;
  password_changed: boolean;
  settings_changed: boolean;
  login_from_new_ip: boolean;
}

export type ManagedUser = AuthenticatedUser;

export const users = {
  list: (params?: { tenant_id?: number; limit?: number; offset?: number }) =>
    api.get<ManagedUser[]>('/admin/users', { params }),
  create: (data: { email: string; password: string; role: string; tenant_id?: number }) =>
    api.post<ManagedUser>('/admin/users', data),
  update: (userId: number, data: { role?: string; is_active?: boolean }) =>
    api.patch<ManagedUser>(`/admin/users/${userId}`, data),
};

export const settings = {
  getNotifications: () => api.get<NotificationPrefs>('/settings/notifications'),
  updateNotifications: (data: NotificationPrefs) => api.put('/settings/notifications', data),
  testChannel: (channel: string) => api.post(`/settings/notifications/test/${channel}`),
  getSystem: () => api.get<SystemConfig>('/settings/system'),
  updateSystem: (data: Partial<SystemConfig>) => api.put('/settings/system', data),
  toggleClipSaving: (enabled: boolean) => api.post(`/settings/toggle/clip-saving?enabled=${enabled}`),
  toggleDetectAll: (enabled: boolean) => api.post(`/settings/toggle/detect-all?enabled=${enabled}`),
  getAccount: () => api.get<AccountInfo>('/settings/account'),
  validatePassword: (password: string) => api.post<PasswordValidation>('/settings/password/validate', { password }),
  changePassword: (current: string, newPass: string) => api.post('/settings/password/change', { current_password: current, new_password: newPass }),
  getNotificationTypes: () => api.get<NotificationTypePrefs>('/settings/notification-types'),
  updateNotificationTypes: (data: NotificationTypePrefs) => api.put('/settings/notification-types', data),
};

export interface CameraProfile {
  id: number;
  camera_id: number;
  name: string;
  template: string;
  is_active: boolean;
  config: Record<string, unknown> | null;
  zone_count: number;
  created_at: string;
  updated_at: string;
}

export interface ProfileTemplate {
  key: string;
  name: string;
  description: string;
  icon: string;
  color: string;
  drawing_tool: 'line' | 'rectangle_polygon';
  zone_types: string[];
  min_zones: number;
  max_zones: number;
  instructions: string;
  status: ProfileTemplateStatus;
  enabled: boolean;
  required_capability: string | null;
  requirement: string | null;
  minimum_accelerator_memory_mb: number | null;
  status_detail: string;
}

export interface Zone {
  id: number;
  profile_id: number;
  camera_id: number;
  name: string;
  zone_type: string;
  polygon: [number, number][];
  config: Record<string, unknown> | null;
  is_enabled: boolean;
}

export const profiles = {
  templates: () => api.get<ProfileTemplate[]>('/profile-templates'),
  listTemplates: () => api.get<ProfileTemplate[]>('/profile-templates'),
  list: (cameraId: number) => api.get<CameraProfile[]>(`/cameras/${cameraId}/profiles`),
  create: (cameraId: number, data: { template: string; name?: string }) =>
    api.post<CameraProfile>(`/cameras/${cameraId}/profiles`, data),
  apply: (
    cameraId: number,
    data: {
      template: string;
      name?: string;
      zones: Array<{
        name: string;
        zone_type: string;
        polygon: [number, number][];
      }>;
    },
  ) => api.post<CameraProfile>(`/cameras/${cameraId}/profiles/apply`, data),
  update: (profileId: number, data: { name?: string; config?: Record<string, unknown> }) =>
    api.patch<CameraProfile>(`/profiles/${profileId}`, data),
  activate: (profileId: number) => api.post<CameraProfile>(`/profiles/${profileId}/activate`, {}),
  delete: (profileId: number) => api.delete(`/profiles/${profileId}`),
};

export const zones = {
  list: (params?: { camera_id?: number; profile_id?: number }) =>
    api.get<Zone[]>('/zones', { params }),
  create: (data: {
    profile_id: number;
    camera_id?: number;
    name: string;
    zone_type: string;
    polygon: [number, number][];
    config?: Record<string, unknown> | null;
    is_enabled?: boolean;
  }) =>
    api.post<Zone>('/zones', data),
  update: (zoneId: number, data: Partial<Zone>) => api.patch<Zone>(`/zones/${zoneId}`, data),
  delete: (zoneId: number) => api.delete(`/zones/${zoneId}`),
  replaceProfile: (
    profileId: number,
    data: Array<{
      id?: number;
      name: string;
      zone_type: string;
      polygon: [number, number][];
      config?: Record<string, unknown> | null;
      is_enabled?: boolean;
    }>,
  ) => api.put<Zone[] | FootageChangeAccepted>(`/profiles/${profileId}/zones`, data),
};

// --- Schedules ---

export interface ProfileSchedule {
  id: number;
  profile_id: number;
  camera_id: number;
  start_time: string;
  end_time: string;
  days_of_week: string;
  is_enabled: boolean;
  created_at: string;
}

export const schedules = {
  list: (cameraId?: number) =>
    api.get<ProfileSchedule[]>('/schedules', { params: cameraId ? { camera_id: cameraId } : {} }),
  create: (data: { profile_id: number; camera_id: number; start_time: string; end_time: string; days_of_week?: string }) =>
    api.post<ProfileSchedule>('/schedules', data),
  update: (id: number, data: Partial<ProfileSchedule>) =>
    api.patch<ProfileSchedule>(`/schedules/${id}`, data),
  delete: (id: number) => api.delete(`/schedules/${id}`),
};

// --- Daily Digest ---

export interface DigestData {
  period_hours: number;
  generated_at: string;
  total_alerts: number;
  unreviewed_alerts: number;
  alerts_by_severity: Record<string, number>;
  alerts_by_type: Record<string, number>;
  alerts_by_camera: Record<string, number>;
  busiest_hour: { hour: number; count: number } | null;
  total_cameras: number;
}

export const digest = {
  get: (hours?: number) => api.get<DigestData>('/digest', { params: { hours } }),
  previewText: (hours?: number) => api.get<{ text: string }>('/digest/preview/text', { params: { hours } }),
  previewHtml: (hours?: number) => api.get<{ html: string }>('/digest/preview/html', { params: { hours } }),
};

// --- Heatmap ---

export interface HeatmapData {
  camera_id: number;
  grid_rows: number;
  grid_cols: number;
  grid_data: number[][];
  total_detections: number;
  source: string;
}

export const heatmap = {
  get: (cameraId: number) => api.get<HeatmapData>(`/heatmap/${cameraId}`),
  history: (cameraId: number, hours?: number) =>
    api.get<HeatmapData[]>(`/heatmap/${cameraId}/history`, { params: { hours } }),
};

// --- Incidents ---

export interface Incident {
  id: number;
  title: string;
  description: string | null;
  status: string;
  severity: string;
  alert_ids: number[];
  camera_ids: number[];
  alert_count: number;
  created_at: string;
  updated_at: string;
  closed_at: string | null;
}

export interface IncidentDetail extends Incident {
  alerts: {
    id: number;
    alert_type: string;
    severity: string;
    confidence: number;
    camera_id: number | null;
    created_at: string;
    thumbnail_path: string | null;
  }[];
}

interface IncidentListResponse {
  items: Incident[];
  total: number;
  limit: number;
  offset: number;
}

export const incidents = {
  list: (params?: { status?: string; limit?: number }) =>
    api.get<IncidentListResponse>('/incidents', { params }),
  get: (id: number) => api.get<IncidentDetail>(`/incidents/${id}`),
  create: (data: { title: string; description?: string; alert_ids?: number[] }) =>
    api.post<Incident>('/incidents', data),
  update: (id: number, data: { title?: string; description?: string; status?: string }) =>
    api.patch<Incident>(`/incidents/${id}`, data),
  addAlerts: (id: number, alertIds: number[]) =>
    api.post<Incident>(`/incidents/${id}/alerts`, { alert_ids: alertIds }),
  exportCsv: (params?: { format?: 'csv'; start?: string; end?: string }) =>
    api.get<Blob>('/incidents/export', {
      params: { format: 'csv', ...params },
      responseType: 'blob',
    }),
  delete: (id: number) => api.delete(`/incidents/${id}`),
};

// --- Timelapse ---

export interface TimelapseInfo {
  filename: string;
  url: string;
  camera_id: number | null;
  size_bytes: number;
  created_at: string;
}

export const timelapse = {
  list: (cameraId?: number) =>
    api.get<TimelapseInfo[]>('/timelapse', { params: cameraId ? { camera_id: cameraId } : {} }),
  downloadUrl: (filename: string) => `/api/timelapse/download/${filename}`,
};

// --- ALPR ---

export interface PlateRead {
  id: number;
  camera_id: number;
  plate_text: string;
  confidence: number;
  direction: string | null;
  thumbnail_path: string | null;
  created_at: string;
}

export interface VOI {
  id: number;
  plate_text: string;
  label: string;
  alert_on_sight: boolean;
  notes: string | null;
  created_at: string;
}

export interface PlateStats {
  total_reads_today: number;
  unique_plates_today: number;
  total_reads_week: number;
  voi_matches_today: number;
}

export const alpr = {
  reads: (params?: { camera_id?: number; plate?: string; hours?: number }) =>
    api.get<PlateRead[]>('/alpr/reads', { params }),
  stats: () => api.get<PlateStats>('/alpr/stats'),
  voiList: () => api.get<VOI[]>('/alpr/voi'),
  voiCreate: (data: { plate_text: string; label: string; alert_on_sight?: boolean; notes?: string }) =>
    api.post<VOI>('/alpr/voi', data),
  voiDelete: (id: number) => api.delete(`/alpr/voi/${id}`),
};

// --- Natural Language Search ---

export interface NLSearchResult {
  frame_id: number;
  camera_id: number;
  similarity: number;
  thumbnail_path: string | null;
  detected_objects: string[] | null;
  created_at: string;
}

export interface NLSearchResponse {
  query: string;
  results: NLSearchResult[];
  total_frames_searched: number;
  clip_available: boolean;
}

export const nlSearch = {
  search: (q: string, params?: { camera_id?: number; hours?: number; top_k?: number }) =>
    api.get<NLSearchResponse>('/nl-search', { params: { q, ...params } }),
};

// --- Face Recognition (People) ---

export type FaceAudience = 'public_facing' | 'employee_only' | 'consented_population' | 'residential_private';
export type FaceOnboardingState = 'not_started' | 'awaiting_confirmation' | 'active';

export interface FaceStatus {
  enabled: boolean;
  models_ready: boolean;
  service: string;
  ready: boolean;
  embedding_model: string;
  embedding_dim: number;
  thresholds: { recognized: number; watchlist: number; source: string; note: string };
  onboarding_state: FaceOnboardingState | string;
  auto_enroll: boolean;
}

export interface FaceSite {
  id: number;
  name: string;
  country: string;
  region: string | null;
  city: string | null;
  site_type: string;
}

export interface FaceCamera {
  id: number;
  name: string;
  audience: FaceAudience | string | null;
  face_recognition_enabled: boolean;
  gate: { open: boolean; reason: string | null; hint: string | null };
  auto_enroll: { active: boolean; reason: string | null };
}

export interface FaceOnboarding {
  onboarding_state: FaceOnboardingState | string;
  policy: {
    version: string;
    text: string;
    hash: string;
    acknowledged: boolean;
    acknowledged_at: string | null;
  };
  site: FaceSite | null;
  cameras: FaceCamera[];
  auto_enroll: {
    enabled: boolean;
    attestation_version: string;
    attestation_text: string;
    daily_cap: number;
    paused_until: string | null;
  };
  last_erasure_at: string | null;
  pending_requests: FootageChangeRequest[];
}

export interface FaceSiteInput {
  name: string;
  country: string;
  region?: string | null;
  city?: string | null;
  site_type: string;
}

export interface FaceCameraUpdate {
  camera_id: number;
  audience: string | null;
  face_recognition_enabled: boolean;
  pending_requests: FootageChangeRequest[];
}

export interface FaceRelease {
  id: number;
  signer_name: string;
  signed_at: string;
  term_end: string;
  release_doc_sha256: string;
  covers_auto_enrollment: boolean;
  covers_suppression: boolean;
  is_minor: boolean;
  parental_release: boolean;
  revoked_at: string | null;
}

export interface FaceReleaseInput {
  signer_name: string;
  signed_at: string;
  term_end: string;
  release_doc_sha256: string;
  covers_auto_enrollment: boolean;
  covers_suppression: boolean;
  is_minor: boolean;
  parental_release: boolean;
}

export interface FaceIdentity {
  id: number;
  name: string;
  label: string | null;
  provisional: boolean;
  status: string;
  release_id: number | null;
  source: string | null;
  first_enrolled_at: string | null;
  last_seen_at: string | null;
  sighting_count: number | null;
  expires_at: string | null;
  has_thumbnail: boolean;
}

export interface FaceSighting {
  id: number;
  identity_id: number | null;
  camera_id: number;
  seen_at: string | null;
  band: string | null;
  provisional: boolean;
  has_thumbnail: boolean;
}

export const faces = {
  status: () => api.get<FaceStatus>('/faces/status'),
  onboarding: () => api.get<FaceOnboarding>('/faces/onboarding'),
  setSite: (data: FaceSiteInput) => api.put<{ id: number; country: string; region: string | null; city: string | null }>(
    '/faces/onboarding/site', data,
  ),
  acknowledge: (policyHash: string) =>
    api.post<{ onboarding_state: string }>('/faces/onboarding/acknowledge', { policy_hash: policyHash }),
  updateCamera: (id: number, data: { audience?: FaceAudience; face_recognition_enabled?: boolean }) =>
    api.patch<FaceCameraUpdate>(`/faces/cameras/${id}`, data),
  requestAutoEnroll: (data: { attested: true; attestation_version: string; daily_cap: number }) =>
    api.post<FootageChangeAccepted>('/faces/auto-enroll', data),
  disableAutoEnroll: () => api.delete<{ auto_enroll_consented: boolean }>('/faces/auto-enroll'),
  listReleases: () => api.get<FaceRelease[]>('/faces/releases'),
  addRelease: (data: FaceReleaseInput) => api.post<FaceRelease>('/faces/releases', data),
  revokeRelease: (id: number) =>
    api.post<{ revoked: boolean; identities_erased: number }>(`/faces/releases/${id}/revoke`),
  listIdentities: (status?: 'provisional' | 'linked') =>
    api.get<FaceIdentity[]>('/faces/identities', { params: status ? { status } : undefined }),
  identityThumbnailPath: (id: number) => `/faces/identities/${id}/thumbnail`,
  linkIdentity: (id: number, data: { release_id: number; name?: string }) =>
    api.post<FaceIdentity>(`/faces/identities/${id}/link`, data),
  renameIdentity: (id: number, name: string) => api.patch<FaceIdentity>(`/faces/identities/${id}`, { name }),
  mergeIdentities: (keepId: number, mergeId: number) =>
    api.post<{ kept: number; samples_moved: number; sightings_moved: number }>(
      '/faces/identities/merge', { keep_id: keepId, merge_id: mergeId },
    ),
  eraseIdentity: (id: number, suppressReleaseId?: number) =>
    api.delete(`/faces/identities/${id}`, {
      params: suppressReleaseId !== undefined ? { suppress_release_id: suppressReleaseId } : undefined,
    }),
  listSightings: (params?: { identity_id?: number; camera_id?: number; limit?: number }) =>
    api.get<FaceSighting[]>('/faces/sightings', { params }),
  sightingThumbnailPath: (id: number) => `/faces/sightings/${id}/thumbnail`,
  /** Images need the session credentials, so they are fetched as blobs (no-store). */
  fetchImage: (path: string) => api.get<Blob>(path, { responseType: 'blob' }),
};

// --- Hotkeys ---

export interface HotkeyBinding {
  id: number;
  name: string;
  key_combo: string;
  camera_id: number;
  profile_id: number;
  is_enabled: boolean;
  created_at: string;
}

export interface HotkeyTriggerResponse {
  triggered: boolean;
  hotkey_name: string;
  profile_id: number;
  profile_name: string;
  camera_id: number;
  camera_name: string;
}

export const hotkeys = {
  list: () => api.get<HotkeyBinding[]>('/hotkeys'),
  create: (data: { name: string; key_combo: string; camera_id: number; profile_id: number }) =>
    api.post<HotkeyBinding>('/hotkeys', data),
  update: (id: number, data: Partial<HotkeyBinding>) =>
    api.patch<HotkeyBinding>(`/hotkeys/${id}`, data),
  delete: (id: number) => api.delete(`/hotkeys/${id}`),
  trigger: (keyCombo: string) =>
    api.post<HotkeyTriggerResponse>(`/hotkeys/trigger/${keyCombo}`),
};

export type FootageChangeStatus = 'pending' | 'approved' | 'rejected' | 'expired' | 'executed' | 'failed';

export interface FootageChangeRequest {
  id: number;
  action: string;
  description: string;
  params: Record<string, unknown>;
  status: FootageChangeStatus;
  requested_by: number;
  required_approvals: number;
  approved_by: number[];
  created_at: string | null;
  expires_at: string | null;
  approved_at: string | null;
  execute_after: string | null;
  resolved_at: string | null;
  result: Record<string, unknown> | null;
  failure_reason: string | null;
}

export interface FootageChangeList {
  can_approve: boolean;
  current_user_id?: number;
  owner_count: number;
  approvals_required: number;
  requests: FootageChangeRequest[];
}

/** Response returned (HTTP 202) by endpoints that now require owner sign-off. */
export interface FootageChangeAccepted {
  status: string;
  detail: string;
  change_request: FootageChangeRequest;
}

export function isPendingApproval(
  response: { status?: number; data?: unknown } | null | undefined,
): boolean {
  return Boolean(
    response &&
      response.status === 202 &&
      response.data &&
      typeof response.data === 'object' &&
      'change_request' in response.data,
  );
}

export const footage = {
  listChanges: (status?: FootageChangeStatus) =>
    api.get<FootageChangeList>('/footage/changes', { params: status ? { status } : undefined }),
  approve: (id: number, body?: { signature_b64?: string; key_id?: string }) =>
    body
      ? api.post<FootageChangeRequest>(`/footage/changes/${id}/approve`, body)
      : api.post<FootageChangeRequest>(`/footage/changes/${id}/approve`),
  reject: (id: number) => api.post<FootageChangeRequest>(`/footage/changes/${id}/reject`),
  listUsers: () => api.get<{ users: TenantUserRole[] }>('/footage/owners'),
  promoteOwner: (userId: number) => api.post(`/footage/owners/${userId}/promote`),
  removeOwner: (userId: number) => api.post(`/footage/owners/${userId}/remove`),
};

export interface TenantUserRole {
  id: number;
  email: string;
  role: string;
  is_owner: boolean;
}

// --- Early Warning Patterns (/api/patterns) ---

export interface PatternInferenceBreaker {
  state: 'closed' | 'open' | 'half_open' | string;
  backoff_s?: number;
  retry_in_s?: number | null;
  opened?: number;
}

export interface PatternInferenceStatus {
  running: boolean;
  reason: string | null;
  provider: string | null;
  model: string | null;
  model_sha256: string | null;
  breaker: PatternInferenceBreaker | null;
  last_error: string | null;
  updated_at: number | null;
}

export interface PatternPolicyState {
  label: string;
  owner_on: boolean;
  effective: boolean;
  enableable: boolean;
  default_on: boolean;
  reason_code: string | null;
  reason: string | null;
  calibrated: boolean;
  calibration_stale: boolean;
  inactive_low_fps?: boolean;
  inactive_reason?: string | null;
}

export interface PatternStatusCamera {
  camera_id: number;
  name: string | null;
  site_id: number | null;
  jurisdiction: string;
  enabled: boolean;
  shadow: boolean;
  sensitivity: 'low' | 'standard' | 'high';
  notice_required: boolean;
  notice_acknowledged: boolean;
  dpia_on_file: boolean;
  in_burst: boolean;
  patterns: Record<string, PatternPolicyState>;
}

export interface PatternStatusCalibrationSummary {
  id: number;
  site_id: number;
  pattern: string;
  kind: 'platt' | 'full' | string;
  self_approved: boolean;
  current: boolean;
  activated_at: string | null;
  n_events: number;
}

export interface PatternStatusResponse {
  kill_switch: boolean;
  inference: PatternInferenceStatus;
  provenance: 'signed_off' | 'pending_signoff' | string;
  model_id: string;
  scorer_version: string;
  cameras: PatternStatusCamera[];
  calibrations: PatternStatusCalibrationSummary[];
}

export interface PatternCameraSettingsResponse {
  camera_id: number;
  camera_name: string;
  site_id: number | null;
  jurisdiction: string;
  restricted: boolean;
  notice_required: boolean;
  notice_acknowledged: boolean;
  notice: {
    version: string;
    text: string;
    cite: string | null;
  } | null;
  eu_notice_text: string | null;
  dpia_on_file: boolean;
  owner: {
    enabled: boolean;
    shadow: boolean;
    sensitivity: 'low' | 'standard' | 'high';
    patterns: Record<string, boolean>;
    weapon_classes: {
      knife: boolean;
      scissors: boolean;
      baseball_bat: boolean;
    };
    venue_crowd: boolean;
  };
  effective: Record<string, unknown> & {
    enabled: boolean;
    shadow: boolean;
    sensitivity: 'low' | 'standard' | 'high';
    patterns: Record<string, boolean>;
    disabled_reasons: Record<string, string>;
    venue_crowd: boolean;
  };
  patterns: Record<string, PatternPolicyState>;
  sensitivities: Array<'low' | 'standard' | 'high'>;
  shadow_pilot_suggested: boolean;
  updated_at: string | null;
  updated_by: number | null;
}

export interface PatternSettingsUpdateBody {
  enabled?: boolean;
  shadow?: boolean;
  sensitivity?: 'low' | 'standard' | 'high';
  patterns?: Record<string, boolean>;
  weapon_classes?: {
    knife?: boolean;
    scissors?: boolean;
    baseball_bat?: boolean;
  };
  venue_crowd?: boolean;
}

export interface PatternSignalItem {
  name: string;
  label: string;
  level: 'low' | 'medium' | 'high' | string;
}

export interface PatternEventSummary {
  id: number;
  camera_id: number;
  camera_name: string | null;
  alert_id: number | null;
  pattern: string;
  label: string;
  stage: 'early_warning' | 'alert' | 'critical' | 'welfare' | 'info';
  severity: string;
  score: number;
  threshold: number;
  calibrated: boolean;
  shadow: boolean;
  delayed: boolean;
  timeline_only: boolean;
  signals: PatternSignalItem[];
  group_size: number;
  effective_fps: number;
  sop_version: number;
  escalation_count: number;
  created_at: string | null;
  has_clip: boolean;
  clip_url: string | null;
  feedback: {
    mine: string | null;
    count: number;
  };
}

export interface PatternFeedbackEntry {
  label: string;
  reason_code: string | null;
  reviewer_role: string;
  created_at: string | null;
  mine: boolean;
}

export interface PatternEventDetail extends PatternEventSummary {
  model: string;
  scorer_version: string;
  sop: {
    stage: string;
    text: string;
    footer: string;
    version: number;
    current_version: number;
  };
  confirmed_rate: {
    text: string;
    n: number;
    date: string | null;
  } | null;
  features?: Record<string, number>;
  feedback_entries?: PatternFeedbackEntry[];
  resolved_label?: string | null;
}

export interface PatternEventsListResponse {
  events: PatternEventSummary[];
  next_before_id: number | null;
}

export interface PatternFeedbackResponse {
  event_id: number;
  label: string;
  reason_code: string | null;
  reviewer_role: string;
  resolved_label: string | null;
}

export interface PatternSopStageEntry {
  text: string;
  text_html: string;
  default: boolean;
}

export interface PatternSopResponse {
  site_id: number;
  version: number;
  stages: Record<string, PatternSopStageEntry>;
  footer: string;
  footer_editable: boolean;
  max_bytes: number;
  updated_at: string | null;
}

export interface PatternDpiaDocumentInfo {
  id: number;
  site_id: number;
  sha256: string;
  size: number;
  uploaded_by: number;
  uploaded_at: string | null;
}

export interface PatternSamplingResponse {
  site_id: number;
  sampling_opt_in: boolean;
  dpia_required: boolean;
  dpia_on_file: boolean;
  dpia: PatternDpiaDocumentInfo | null;
  samples_stored: number;
  max_age_days: number;
  policy_text: string | null;
}

export interface PatternFairnessResult {
  eligible: boolean;
  flag: boolean;
  z: number | null;
  p: number | null;
  events: number;
  exposure_hours: number;
  expected?: number;
}

export interface PatternCameraStatistic {
  camera_id: number;
  camera_name: string;
  n_labeled: number;
  precision: number | null;
  false_alerts_per_camera_day: number | null;
  alert_events_7d: number;
  noisy_camera_suggestion: boolean;
  fairness: PatternFairnessResult | null;
}

export interface PatternCalibrationRow {
  id: number;
  site_id: number;
  pattern: string;
  label: string;
  kind: 'platt' | 'full' | string;
  status: 'proposed' | 'active' | 'rolled_back' | 'rejected' | 'stale' | string;
  n_events: number;
  n_pos: number;
  n_neg: number;
  bias: number;
  scale: number | null;
  weights: Record<string, number> | null;
  has_laplace_hessian?: boolean;
  conformal_q?: Record<string, number> | null;
  eprocess_cfg?: Record<string, unknown> | null;
  model: string;
  scorer_version: string;
  current: boolean;
  proposed_by: number | null;
  approved_by: number | null;
  self_approved: boolean;
  created_at: string | null;
  activated_at: string | null;
}

export interface PatternCalibrationOverview {
  model_id: string;
  scorer_version: string;
  cameras: PatternCameraStatistic[];
  calibrations: PatternCalibrationRow[];
  last_refit_at: string | null;
  requirements: {
    min_events: number;
    min_positives: number;
    full_min_positives: number;
    full_min_negatives: number;
    fairness_min_camera_hours: number;
  };
  notes: string[];
}

export const patterns = {
  status: () => api.get<PatternStatusResponse>('/patterns/status'),
  getCameraSettings: (cameraId: number) =>
    api.get<PatternCameraSettingsResponse>(`/patterns/cameras/${cameraId}/settings`),
  putCameraSettings: (cameraId: number, data: PatternSettingsUpdateBody) =>
    api.put<PatternCameraSettingsResponse>(`/patterns/cameras/${cameraId}/settings`, data),
  acknowledgeNotice: (cameraId: number, noticeVersion: string) =>
    api.post<PatternCameraSettingsResponse>(`/patterns/cameras/${cameraId}/notice-ack`, {
      notice_version: noticeVersion,
    }),
  listEvents: (params?: {
    camera_id?: number;
    pattern?: string;
    stage?: string;
    since?: string;
    shadow?: boolean;
    before_id?: number;
    limit?: number;
  }) => api.get<PatternEventsListResponse>('/patterns/events', { params }),
  getEvent: (eventId: number) => api.get<PatternEventDetail>(`/patterns/events/${eventId}`),
  postFeedback: (
    eventId: number,
    data: {
      label: 'true_escalated' | 'true_resolved' | 'false_benign' | 'unsure';
      reason_code?:
        | 'play'
        | 'hug'
        | 'sport'
        | 'staff'
        | 'dance'
        | 'other'
        | 'person_ok'
        | 'assistance_given'
        | 'exclusion_zone_missed'
        | null;
    },
  ) => api.post<PatternFeedbackResponse>(`/patterns/events/${eventId}/feedback`, data),
  getSop: (siteId: number) => api.get<PatternSopResponse>(`/patterns/sites/${siteId}/sop`),
  getSops: (siteId: number) => api.get<PatternSopResponse>(`/patterns/sites/${siteId}/sop`),
  putSop: (siteId: number, stages: Record<string, string | null>) =>
    api.put<PatternSopResponse>(`/patterns/sites/${siteId}/sop`, { stages }),
  getSampling: (siteId: number) => api.get<PatternSamplingResponse>(`/patterns/sites/${siteId}/sampling`),
  putSampling: (siteId: number, optIn: boolean) =>
    api.put<PatternSamplingResponse>(`/patterns/sites/${siteId}/sampling`, { opt_in: optIn }),
  uploadDpia: (siteId: number, file: File) => {
    const form = new FormData();
    form.append('file', file);
    return api.post<PatternDpiaDocumentInfo>(`/patterns/sites/${siteId}/dpia`, form);
  },
  downloadDpia: (siteId: number) =>
    api.get<Blob>(`/patterns/sites/${siteId}/dpia`, { responseType: 'blob' }),
  getCalibration: () => api.get<PatternCalibrationOverview>('/patterns/calibration'),
  proposeCalibration: (data: { site_id: number; pattern: string; use_samples?: boolean }) =>
    api.post<PatternCalibrationRow>('/patterns/calibration/propose', data),
  approveCalibration: (calibrationId: number) =>
    api.post<PatternCalibrationRow>(`/patterns/calibration/${calibrationId}/approve`),
  rejectCalibration: (calibrationId: number) =>
    api.post<PatternCalibrationRow>(`/patterns/calibration/${calibrationId}/reject`),
  rollbackCalibration: (calibrationId: number) =>
    api.post<PatternCalibrationRow>(`/patterns/calibration/${calibrationId}/rollback`),
};

// --- Sequential Risk & Adaptive Conformal Uncertainty (/api/patterns/risk) ---

export interface PatternRiskCameraEntry {
  camera_id: number;
  camera_name: string;
  site_id: number | null;
  shadow?: boolean;
  telemetry: {
    epistemic_sd: number;
    max_log_e: number;
  } | null;
}

export interface PatternRiskStatusResponse {
  v: number;
  model_id: string;
  scorer_version: string;
  regimes: string[];
  eprocess_defaults: {
    alpha_target: number;
    tau_0: number;
    lambda_max: number;
    e_floor: number;
  };
  enet: {
    provisioned: boolean;
    name?: string;
    filename: string;
    sha256: string | null;
    size_bytes?: number;
    opset_version: number | null;
    dtype?: string;
    window_t: number;
    feature_dim: number;
    scorer_version?: string;
  };
  cameras: PatternRiskCameraEntry[];
  calibrations: Array<{
    id: number;
    site_id: number;
    pattern: string;
    kind: string;
    current: boolean;
    has_laplace_hessian: boolean;
    conformal_q: Record<string, number> | null;
    eprocess_cfg: Record<string, unknown> | null;
  }>;
}

export interface PatternRiskFairnessResponse {
  q_fdr: number;
  fdr_method: string;
  precision_bound_method: string;
  flagged_camera_ids: number[];
  cameras: PatternCameraStatistic[];
  shrunk_intercepts: Array<{
    calibration_id: number;
    site_id: number;
    pattern: string;
    camera_intercepts: Record<string, number>;
  }>;
}

export interface PatternRiskTrainingWindow {
  pattern: string;
  label: number;
  sampling_propensity: number;
  role_weight: number;
  base_logit: number;
  frames: Array<Record<string, number>>;
}

export interface PatternRiskExportResponse {
  v: number;
  model_id: string;
  scorer_version: string;
  window_t: number;
  feature_order: string[];
  pattern_order: string[];
  count: number;
  windows: PatternRiskTrainingWindow[];
}

export const patternRisk = {
  status: () => api.get<PatternRiskStatusResponse>('/patterns/risk/status'),
  fairness: (qFdr?: number) =>
    api.get<PatternRiskFairnessResponse>('/patterns/risk/fairness', {
      params: qFdr !== undefined ? { q_fdr: qFdr } : undefined,
    }),
  exportTrainingWindows: (params?: { site_id?: number; pattern?: string; limit?: number }) =>
    api.get<PatternRiskExportResponse>('/patterns/risk/export-training-windows', { params }),
};

// --- GPU Runtime Telemetry (/api/system/gpu) ---

export interface GpuVramSlotInfo {
  name: string;
  cap_mb: number;
  allocated_mb: number;
  free_mb: number;
  allocations: Record<string, number>;
}

export interface GpuVramLedgerResponse {
  source: string;
  total_memory_mb?: number;
  guard_headroom_mb?: number;
  total_allocated_mb?: number;
  slots?: Record<string, GpuVramSlotInfo>;
  [key: string]: unknown;
}

export interface GpuVoiScheduleResponse {
  source: string;
  actions: Record<string, number>;
  action_names: Record<string, string>;
  pinned_cameras: number[];
  lambda_shadow_price: number;
  budget_ms: number;
  total_cost_ms: number;
  nvml_headroom: number;
  solve_ms: number;
  bandit_active: boolean;
  device: string;
  updated_at: number;
}

export interface GpuNvmlResponse {
  source: string;
  temp_c: number | null;
  power_w: number | null;
  vram_used_mb: number | null;
  vram_total_mb: number | null;
  setpoint_c: number;
  cutoff_c: number;
  error_c: number;
  integral_c_s: number;
  derivative_c_per_s: number;
  budget_ms: number;
  max_budget_ms: number;
  emergency_floor_ms: number;
  encode_fps_scale: number;
  tier: string;
  emergency_cutoff: boolean;
  updated_at: number;
}

export interface GpuVoiTrajectoriesResponse {
  schema_version: number;
  fields: string[];
  biometric_fields_present: boolean;
  count: number;
  trajectories: Array<{
    kinematic_entropy: number;
    epistemic_sd: number;
    zone_risk: number;
    nvml_headroom: number;
    action_a: number;
    gpu_ms: number;
    alert_info_gain: number;
  }>;
}

export const gpuRuntime = {
  ledger: () => api.get<GpuVramLedgerResponse>('/system/gpu/ledger'),
  voiSchedule: () => api.get<GpuVoiScheduleResponse>('/system/gpu/voi-schedule'),
  nvml: () => api.get<GpuNvmlResponse>('/system/gpu/nvml'),
  exportVoiTrajectories: (limit?: number) =>
    api.get<GpuVoiTrajectoriesResponse>('/system/gpu/export-voi-trajectories', {
      params: limit !== undefined ? { limit } : undefined,
    }),
};

// --- Provenance Attestation & RoT Epochs (/api/trust/provenance) ---

export interface ProvenanceReceiptResponse {
  id: number;
  alert_id: number;
  tenant_id: number;
  camera_id: number | null;
  clip_sha256: string;
  observed_clip_sha256: string | null;
  gop_count: number;
  gop_merkle_root: string;
  sei_chain_head: string;
  sei_chain_valid: boolean;
  remux_mode: string;
  gop_forensic_score: number | null;
  model_sha256: string | null;
  trt_hmac: string | null;
  calibration_version: string | null;
  epoch_id: number;
  public_key_fingerprint: string;
  signature_b64: string;
  verified: boolean;
  message: string;
  created_at: string;
}

export interface VerifyClipResponse {
  valid: boolean;
  gop_count: number;
  gop_merkle_root: string;
  sei_chain_head: string;
  epochs_seen: number[];
  corrupted_gop_seq: number | null;
  reason: string | null;
}

export interface ProvenanceEpochRecord {
  vault_id: string;
  epoch_id: number;
  public_key_fingerprint: string;
  public_key_pem?: string;
  created_at?: string;
  [key: string]: unknown;
}

export interface ProvenanceEpochsResponse {
  vault_id: string;
  current_epoch_id: number;
  backend_type: string;
  tpm_2_0_present: boolean;
  epochs: ProvenanceEpochRecord[];
}

export interface OwnerApprovalKeyResponse {
  key_id: string;
  tenant_id: number;
  user_id: number;
  algorithm: string;
  label: string;
  is_active: boolean;
  created_at: string;
}

export interface ProvenanceWsTicketResponse {
  ticket: string;
  expires_in: number;
  single_use: boolean;
  scope: string;
}

export const provenance = {
  receipt: (alertId: number) =>
    api.get<ProvenanceReceiptResponse>(`/trust/provenance/receipts/${alertId}`),
  verifyClip: (data: {
    clip_base64: string;
    expected_camera_id?: number | null;
    expected_gop_merkle_root?: string | null;
    expected_gop_count?: number | null;
    codec?: 'h264' | 'hevc';
  }) => api.post<VerifyClipResponse>('/trust/provenance/verify-clip', data),
  epochs: () => api.get<ProvenanceEpochsResponse>('/trust/provenance/epochs'),
  rotateEpoch: () =>
    api.post<{ rotated: boolean; epoch: ProvenanceEpochRecord }>('/trust/provenance/epochs/rotate'),
  registerOwnerKey: (data: { public_key_b64: string; algorithm?: string; label?: string }) =>
    api.post<OwnerApprovalKeyResponse>('/trust/provenance/owner-keys', data),
  issueWsTicket: (data?: { scope?: string; alert_id?: number | null }) =>
    api.post<ProvenanceWsTicketResponse>('/trust/provenance/ws-ticket', data),
  consumeWsTicket: (data: { ticket: string; expected_scope?: string | null }) =>
    api.post<{ consumed: boolean; claims: Record<string, unknown> }>(
      '/trust/provenance/ws-ticket/consume',
      data,
    ),
};

export default api;
