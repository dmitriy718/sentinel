import axios from 'axios';

const api = axios.create({
  baseURL: '/api',
});

api.interceptors.request.use((config) => {
  const token = localStorage.getItem('token');
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

api.interceptors.response.use(
  (response) => response,
  (error) => {
    if (error.response?.status === 401) {
      localStorage.removeItem('token');
      window.location.href = '/login';
    }
    return Promise.reject(error);
  }
);

export interface LoginResponse {
  access_token: string;
  refresh_token: string;
}

export interface Alert {
  id: number;
  camera_id: number;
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
  subscription_tier: string;
  storage_quota_gb: number;
  tenant_name: string;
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
  login: (email: string, password: string) =>
    api.post<LoginResponse>('/auth/login', { email, password }),
  me: () => api.get('/auth/me'),
};

export const cameras = {
  list: () => api.get<Camera[]>('/cameras'),
  create: (data: { name: string; source_type: string; source_uri: string }) =>
    api.post<Camera>('/cameras', data),
  delete: (cameraId: number) => api.delete(`/cameras/${cameraId}`),
};

export const alerts = {
  list: (params?: { camera_id?: number; severity?: string; limit?: number }) =>
    api.get<Alert[]>('/alerts', { params }),
  get: (id: number) => api.get<Alert>(`/alerts/${id}`),
  updateStatus: (id: number, status: string) =>
    api.patch(`/alerts/${id}/status?new_status=${status}`),
};

export const analytics = {
  peopleCount: () => api.get('/analytics/people-count'),
  alertSummary: (days?: number) =>
    api.get('/analytics/alert-summary', { params: { days } }),
};

export const parking = {
  status: () => api.get('/parking/status'),
  summary: () => api.get<ParkingSummary>('/parking/summary'),
};

export const systemApi = {
  health: () => api.get<SystemHealth>('/system/health'),
};

export const stream = {
  getTicket: () => api.post<{ ticket: string; expires_in: number }>('/stream/ticket'),
};

export interface PasswordValidation {
  valid: boolean;
  min_length: boolean;
  has_uppercase: boolean;
  has_number: boolean;
  has_symbol: boolean;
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
  list: (cameraId: number) => api.get<CameraProfile[]>(`/cameras/${cameraId}/profiles`),
  create: (cameraId: number, data: { template: string; name?: string }) =>
    api.post<CameraProfile>(`/cameras/${cameraId}/profiles`, data),
  update: (profileId: number, data: { name?: string; config?: Record<string, unknown> }) =>
    api.patch<CameraProfile>(`/profiles/${profileId}`, data),
  activate: (profileId: number) => api.post<CameraProfile>(`/profiles/${profileId}/activate`, {}),
  delete: (profileId: number) => api.delete(`/profiles/${profileId}`),
};

export const zones = {
  list: (params?: { camera_id?: number; profile_id?: number }) =>
    api.get<Zone[]>('/zones', { params }),
  create: (data: { profile_id: number; name: string; zone_type: string; polygon: [number, number][] }) =>
    api.post<Zone>('/zones', data),
  update: (zoneId: number, data: Partial<Zone>) => api.patch<Zone>(`/zones/${zoneId}`, data),
  delete: (zoneId: number) => api.delete(`/zones/${zoneId}`),
};

export default api;
