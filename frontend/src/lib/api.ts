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

export const auth = {
  login: (email: string, password: string) =>
    api.post<LoginResponse>('/auth/login', { email, password }),
  me: () => api.get('/auth/me'),
};

export const cameras = {
  list: () => api.get<Camera[]>('/cameras'),
  create: (data: { name: string; source_type: string; source_uri: string }) =>
    api.post<Camera>('/cameras', data),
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

export const system = {
  health: () => api.get<SystemHealth>('/system/health'),
};

export default api;
