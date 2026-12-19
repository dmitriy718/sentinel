import { http, HttpResponse } from 'msw'

export const handlers = [
  // Auth
  http.post('/api/auth/login', async ({ request }) => {
    const body = (await request.json()) as Record<string, string>
    if (body.email === 'test@test.com' && body.password === 'password123') {
      return HttpResponse.json({
        access_token: 'mock-jwt-token',
        refresh_token: 'mock-refresh-token',
        password_change_required: false,
      })
    }
    return HttpResponse.json({ detail: 'Invalid credentials' }, { status: 401 })
  }),

  http.post('/api/auth/refresh', () => {
    return HttpResponse.json({
      password_change_required: false,
    })
  }),

  http.post('/api/auth/logout', () => {
    return HttpResponse.json({ status: 'logged_out' })
  }),

  http.get('/api/auth/me', () => {
    return HttpResponse.json({
      id: 1,
      email: 'test@test.com',
      role: 'owner',
      tenant_id: 1,
      is_active: true,
      is_platform_admin: false,
      password_change_required: false,
    })
  }),

  http.get('/api/admin/users', () => {
    return HttpResponse.json([
      {
        id: 1,
        email: 'test@test.com',
        role: 'owner',
        tenant_id: 1,
        is_active: true,
        is_platform_admin: false,
        password_change_required: false,
      },
      {
        id: 2,
        email: 'guard@test.com',
        role: 'viewer',
        tenant_id: 1,
        is_active: true,
        is_platform_admin: false,
        password_change_required: false,
      },
    ])
  }),

  http.post('/api/admin/users', async ({ request }) => {
    const body = (await request.json()) as { email: string; role?: string; tenant_id?: number }
    return HttpResponse.json(
      {
        id: 3,
        email: body.email,
        role: body.role ?? 'viewer',
        tenant_id: body.tenant_id ?? 1,
        is_active: true,
        is_platform_admin: false,
        password_change_required: true,
      },
      { status: 201 },
    )
  }),

  http.patch('/api/admin/users/:id', async ({ params, request }) => {
    const body = (await request.json()) as { role?: string; is_active?: boolean }
    return HttpResponse.json({
      id: Number(params.id),
      email: 'guard@test.com',
      role: body.role ?? 'viewer',
      tenant_id: 1,
      is_active: body.is_active ?? true,
      is_platform_admin: false,
      password_change_required: false,
    })
  }),

  // Cameras
  http.get('/api/cameras', () => {
    return HttpResponse.json([
      { id: 1, name: 'Front Door', source_type: 'rtsp', source_uri: 'rtsp://192.168.1.100', resolution: '1920x1080', fps: 30, is_enabled: true, is_online: true },
      { id: 2, name: 'Parking Lot', source_type: 'rtsp', source_uri: 'rtsp://192.168.1.101', resolution: '1920x1080', fps: 30, is_enabled: true, is_online: false },
    ])
  }),

  http.get('/api/cameras/detect', () => {
    return HttpResponse.json([
      { path: '0', name: 'Laptop Camera', source_type: 'usb', resolution: '1280x720', fps: 30, in_use: false },
    ])
  }),

  http.post('/api/cameras', async ({ request }) => {
    const body = (await request.json()) as Record<string, string | number>
    return HttpResponse.json({
      id: 3,
      ...body,
      is_enabled: true,
      is_online: false,
    }, { status: 201 })
  }),

  // Alerts
  http.get('/api/alerts', () => {
    return HttpResponse.json([
      { id: 1, camera_id: 1, zone_id: null, alert_type: 'intrusion', severity: 'critical', confidence: 0.95, status: 'new', created_at: new Date().toISOString(), thumbnail_path: null },
      { id: 2, camera_id: 1, zone_id: null, alert_type: 'person', severity: 'high', confidence: 0.88, status: 'new', created_at: new Date(Date.now() - 3600000).toISOString(), thumbnail_path: null },
      { id: 3, camera_id: 2, zone_id: null, alert_type: 'vehicle', severity: 'medium', confidence: 0.75, status: 'reviewed', created_at: new Date(Date.now() - 86400000).toISOString(), thumbnail_path: null },
    ])
  }),

  http.get('/api/alerts/:id', ({ params }) => {
    return HttpResponse.json({
      id: Number(params.id), camera_id: 1, zone_id: null, alert_type: 'intrusion',
      severity: 'critical', confidence: 0.95, status: 'new',
      created_at: new Date().toISOString(), thumbnail_path: null, clip_path: null,
    })
  }),

  http.patch('/api/alerts/:id/status', () => {
    return HttpResponse.json({ status: 'reviewed' })
  }),

  // Analytics
  http.get('/api/analytics/people-count', () => {
    return HttpResponse.json({ entered_today: 45, exited_today: 30, currently_inside: 15, camera_id: null })
  }),

  http.get('/api/analytics/alert-summary', () => {
    return HttpResponse.json([
      { alert_type: 'intrusion', count: 12, last_seen: new Date().toISOString() },
      { alert_type: 'person', count: 8, last_seen: new Date().toISOString() },
    ])
  }),

  http.get('/api/analytics/dashboard-summary', () => {
    return HttpResponse.json({
      alerts_today: 3,
      unreviewed_alerts: 2,
      critical_alerts_today: 1,
    })
  }),

  http.get('/api/analytics/activity-heatmap', () => {
    return HttpResponse.json({
      days: ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'],
      hours: Array.from({ length: 24 }, (_, hour) => hour),
      counts: Array.from({ length: 7 }, () => Array(24).fill(0)),
    })
  }),

  // Parking
  http.get('/api/parking/summary', () => {
    return HttpResponse.json({ total_spots: 50, occupied: 30, available: 20, verified: 25, unverified: 5 })
  }),

  http.get('/api/parking/status', () => {
    return HttpResponse.json({ status: 'active' })
  }),

  // System
  http.get('/api/system/health', () => {
    return HttpResponse.json({
      cpu_percent: 45, memory_percent: 60, memory_used_mb: 3000,
      disk_percent: 40, disk_used_gb: 20, gpu_temp_c: 55,
      cpu_temp_c: 50, uptime_seconds: 86400, safe_mode: false,
    })
  }),

  http.get('/api/system/readiness', () => {
    return HttpResponse.json({
      ready: true,
      architecture: 'amd64',
      resource_mode: 'balanced',
      checks: [
        { key: 'database', ready: true, detail: 'Database query completed', action: null },
        { key: 'redis', ready: true, detail: 'Connected', action: null },
        { key: 'model', ready: true, detail: 'yolov8s (fp16)', action: null },
        { key: 'gpu', ready: true, detail: 'NVIDIA CUDA', action: null },
      ],
    })
  }),

  http.get('/api/system/capabilities', () => {
    return HttpResponse.json({
      architecture: 'amd64',
      model: 'yolov8s',
      precision: 'fp16',
      model_ready: true,
      capabilities: [
        { key: 'digest', available: true, ready: true, label: 'Digest', reason: null },
        { key: 'analytics', available: true, ready: true, label: 'Analytics', reason: null },
        { key: 'schedules', available: true, ready: true, label: 'Schedules', reason: null },
      ],
      profile_templates: ['restricted_area'],
    })
  }),

  http.get('/api/onboarding/status', () => {
    return HttpResponse.json({
      is_completed: true,
      current_step: 4,
      completed_steps: [1, 2, 3, 4],
      step_data: {},
    })
  }),

  http.post('/api/onboarding/complete', () => {
    return HttpResponse.json({ is_completed: true })
  }),

  http.get('/api/trust/provenance/epochs', () => {
    return HttpResponse.json({
      vault_id: 'vault-local',
      current_epoch_id: 1,
      backend_type: 'file_vault',
      tpm_2_0_present: false,
      epochs: [{ vault_id: 'vault-local', epoch_id: 1, public_key_fingerprint: 'abcd1234' }],
    })
  }),

  http.get('/api/system/gpu/nvml', () => {
    return HttpResponse.json({
      source: 'local_governor',
      temp_c: 58,
      power_w: 95,
      vram_used_mb: 3120,
      vram_total_mb: 8192,
      setpoint_c: 82,
      cutoff_c: 93,
      error_c: 0,
      integral_c_s: 0,
      derivative_c_per_s: 0,
      budget_ms: 28,
      max_budget_ms: 28,
      emergency_floor_ms: 6.5,
      encode_fps_scale: 1,
      tier: 'nominal',
      emergency_cutoff: false,
      updated_at: Date.now() / 1000,
    })
  }),

  http.get('/api/system/gpu/voi-schedule', () => {
    return HttpResponse.json({
      source: 'local_scheduler',
      actions: { '1': 3 },
      action_names: { '1': 'full_30fps' },
      pinned_cameras: [],
      lambda_shadow_price: 0,
      budget_ms: 28,
      total_cost_ms: 6.4,
      nvml_headroom: 1,
      solve_ms: 0.1,
      bandit_active: false,
      device: 'cuda:0',
      updated_at: Date.now() / 1000,
    })
  }),

  http.get('/api/system/gpu/ledger', () => {
    return HttpResponse.json({
      source: 'local_ledger',
      total_memory_mb: 8192,
      guard_headroom_mb: 2960,
      total_allocated_mb: 3120,
      slots: {},
    })
  }),

  http.get('/api/system/continuity', () => {
    return HttpResponse.json({
      alert_stream: { pending: 0, dead_letter: 0, reachable: true },
      notifications_pending: 0,
      webhooks_pending: 0,
      webhooks_failed: 0,
      data_loss_detected: false,
    })
  }),

  http.get('/api/system/model-recommendation', () => {
    return HttpResponse.json({
      hardware: {
        architecture: 'amd64',
        system_memory_gb: 32,
        gpu_name: 'NVIDIA GeForce RTX 5090 Laptop GPU',
        gpu_memory_mb: 24463,
        device_model: null,
      },
      current: {
        model: 'yolov8s',
        precision: 'fp16',
        input_size: 640,
        resource_mode: 'balanced',
        provisioned: true,
      },
      recommendation: {
        name: 'yolo11x',
        label: 'YOLO11 Extra Large',
        rank: 5,
        parameters_millions: 56.9,
        artifact_size_bytes: 114636239,
        installed: false,
        precision: 'fp16',
        input_size: 640,
        resource_mode: 'detail',
        camera_count: 1,
        rationale: [
          'High-end NVIDIA GPU with 23 GB VRAM',
          'Recommendation budgeted for 1 active camera(s)',
        ],
        active: false,
      },
      available_detectors: [],
    })
  }),

  http.post('/api/system/model-recommendation/apply', () => {
    return HttpResponse.json({
      status: 'applied',
      model: 'yolo11x',
      restart_requested: true,
      recommendation: {},
    })
  }),

  http.get('/api/footage/changes', () => {
    return HttpResponse.json({
      can_approve: true,
      owner_count: 1,
      approvals_required: 1,
      requests: [],
    })
  }),

  http.get('/api/settings/system', () => {
    return HttpResponse.json({
      confidence_threshold: 0.5,
      retention_days: 30,
      clip_saving: true,
      detect_all: true,
      model_name: 'yolov8s',
      precision: 'fp16',
      input_size: 640,
      resource_mode: 'balanced',
      subscription_tier: 'basic',
      storage_quota_gb: 100,
      tenant_name: 'Sentinel Demo',
      can_manage_appliance: true,
      timezone: 'America/New_York',
    })
  }),

  http.get('/api/settings/account', () => {
    return HttpResponse.json({
      tenant_name: 'Sentinel Demo',
      subscription_tier: 'basic',
      storage_quota_gb: 100,
      user_email: 'test@test.com',
      user_role: 'owner',
      support_contact: 'support@horizonsvc.com',
      support_phone: '864-555-0100',
    })
  }),

  // Stream
  http.get('/api/stream/config', () => {
    return HttpResponse.json({
      live_transport: 'websocket',
      live_path: '/ws/live/{camera_id}',
      whep_enabled: false,
      whep_path: null,
      whep_ice_servers: [],
      max_viewers_per_camera: 4,
      max_sockets_per_user: 6,
      max_fps: 15,
      session_max_hours: 12,
    })
  }),
  http.post('/api/stream/ticket', () => {
    return HttpResponse.json({ ticket: 'mock-ticket', expires_in: 300 })
  }),

  // AI Vision live view
  http.get('/api/live/preferences', () => {
    return HttpResponse.json({ mode: 'guard', allowed_modes: ['guard', 'analyst', 'cinematic'], role: 'owner', names_visible: true })
  }),
  http.put('/api/live/preferences', async ({ request }) => {
    const body = (await request.json()) as { mode: string }
    return HttpResponse.json({ mode: body.mode, allowed_modes: ['guard', 'analyst', 'cinematic'], role: 'owner', names_visible: true })
  }),
  http.get('/api/inference/trace/:cameraId', ({ params }) => {
    return HttpResponse.json({
      camera_id: Number(params.cameraId),
      entries: [],
      cursor: null,
      inference: { state: 'running', device: 'GPU' },
      models: [{ stage: 'detect', name: 'yolov8s', available: true }],
    })
  }),

  // Schedules
  http.get('/api/schedules', () => {
    return HttpResponse.json([
      { id: 1, profile_id: 1, camera_id: 1, start_time: '08:00', end_time: '18:00', days_of_week: '0,1,2,3,4', is_enabled: true, created_at: new Date().toISOString() },
    ])
  }),

  http.post('/api/schedules', () => {
    return HttpResponse.json(
      { id: 2, profile_id: 1, camera_id: 1, start_time: '08:00', end_time: '18:00', days_of_week: '0,1,2,3,4', is_enabled: true, created_at: new Date().toISOString() },
      { status: 201 },
    )
  }),

  http.delete('/api/schedules/:id', () => {
    return new HttpResponse(null, { status: 204 })
  }),

  http.patch('/api/schedules/:id', () => {
    return HttpResponse.json(
      { id: 1, profile_id: 1, camera_id: 1, start_time: '08:00', end_time: '18:00', days_of_week: '0,1,2,3,4', is_enabled: false, created_at: new Date().toISOString() },
    )
  }),

  // Profiles (for schedules page)
  http.get('/api/cameras/:id/profiles', () => {
    return HttpResponse.json([
      { id: 1, camera_id: 1, name: 'Daytime', template: 'general', is_active: true, config: null, zone_count: 2, created_at: new Date().toISOString(), updated_at: new Date().toISOString() },
    ])
  }),

  http.get('/api/profile-templates', () => {
    const base = {
      drawing_tool: 'rectangle_polygon',
      min_zones: 1,
      max_zones: 4,
      instructions: 'Draw a zone.',
      status: 'ready',
      enabled: true,
      required_capability: null,
      requirement: null,
      minimum_accelerator_memory_mb: null,
      status_detail: 'Ready with the active verified model',
    }
    return HttpResponse.json([
      { ...base, key: 'foot_traffic', name: 'Foot Traffic', description: 'Count doorway crossings.', icon: '👣', color: '#22c55e', drawing_tool: 'line', zone_types: ['entry_line'] },
      { ...base, key: 'restricted_area', name: 'Restricted Area', description: 'Alert when a person enters.', icon: '🚫', color: '#ef4444', max_zones: 3, zone_types: ['restricted'] },
      { ...base, key: 'merchandise_watch', name: 'Merchandise Watch', description: 'Monitor merchandise areas.', icon: '🛍️', color: '#f59e0b', max_zones: 5, zone_types: ['merchandise'] },
      { ...base, key: 'parking', name: 'Parking', description: 'Track parking spot occupancy.', icon: '🅿️', color: '#3b82f6', max_zones: 50, zone_types: ['parking_spot'] },
      { ...base, key: 'property_boundary', name: 'Property Boundary', description: 'Monitor property perimeter.', icon: '🏠', color: '#06b6d4', max_zones: 2, zone_types: ['property'] },
      { ...base, key: 'anti_theft', name: 'Anti-Theft', description: 'Monitor checkout and exit flow.', icon: '🛡️', color: '#8b5cf6', min_zones: 2, zone_types: ['checkout', 'exit_zone'] },
      {
        ...base,
        key: 'weapons_scan',
        name: 'Weapons Scan',
        description: 'Detect weapons with a compatible model.',
        icon: '⚠️',
        color: '#dc2626',
        max_zones: 3,
        zone_types: ['weapons_scan'],
        status: 'module_required',
        enabled: false,
        required_capability: 'weapon_detection',
        requirement: 'Approved weapon-detection model',
        minimum_accelerator_memory_mb: 6144,
        status_detail: 'Provision an approved specialist weapon model',
      },
      { ...base, key: 'queue_monitor', name: 'Queue Monitor', description: 'Monitor checkout queue length.', icon: '👥', color: '#14b8a6', max_zones: 6, zone_types: ['queue_zone'] },
      { ...base, key: 'smoke_fire', name: 'Smoke & Fire', description: 'Detect smoke or flames.', icon: '🔥', color: '#f97316', zone_types: ['smoke_fire_zone'] },
      { ...base, key: 'license_plate', name: 'License Plate Reader', description: 'Read license plates.', icon: '🚗', color: '#6366f1', zone_types: ['alpr_zone'] },
      { ...base, key: 'face_recognition', name: 'Face Recognition', description: 'Scan consented face zones.', icon: '🙂', color: '#a855f7', zone_types: ['face_zone'] },
    ])
  }),

  // Incidents
  http.get('/api/incidents', () => {
    return HttpResponse.json({
      items: [
        { id: 1, title: 'Break-in Attempt', description: 'Suspicious activity', status: 'open', severity: 'critical', alert_ids: [1, 2], camera_ids: [1], alert_count: 2, created_at: new Date().toISOString(), updated_at: new Date().toISOString(), closed_at: null },
      ],
      total: 1,
      limit: 50,
      offset: 0,
    })
  }),

  http.get('/api/incidents/:id', ({ params }) => {
    return HttpResponse.json({
      id: Number(params.id), title: 'Break-in Attempt', description: 'Suspicious activity',
      status: 'open', severity: 'critical', alert_ids: [1, 2], camera_ids: [1], alert_count: 2,
      created_at: new Date().toISOString(), updated_at: new Date().toISOString(), closed_at: null,
      alerts: [
        { id: 1, alert_type: 'intrusion', severity: 'critical', confidence: 0.95, camera_id: 1, created_at: new Date().toISOString(), thumbnail_path: null },
        { id: 2, alert_type: 'person', severity: 'high', confidence: 0.88, camera_id: 1, created_at: new Date(Date.now() - 60000).toISOString(), thumbnail_path: null },
      ],
    })
  }),

  http.post('/api/incidents', () => {
    return HttpResponse.json(
      { id: 2, title: 'New Incident', description: null, status: 'open', severity: 'low', alert_ids: [], camera_ids: [], alert_count: 0, created_at: new Date().toISOString(), updated_at: new Date().toISOString(), closed_at: null },
      { status: 201 },
    )
  }),

  http.patch('/api/incidents/:id', () => {
    return HttpResponse.json({
      id: 1, title: 'Break-in Attempt', description: 'Suspicious activity',
      status: 'closed', severity: 'critical', alert_ids: [1, 2], camera_ids: [1], alert_count: 2,
      created_at: new Date().toISOString(), updated_at: new Date().toISOString(), closed_at: new Date().toISOString(),
    })
  }),

  http.delete('/api/incidents/:id', () => {
    return new HttpResponse(null, { status: 204 })
  }),

  http.post('/api/incidents/:id/alerts', async ({ params, request }) => {
    const body = (await request.json()) as { alert_ids?: number[] }
    const ids = body.alert_ids ?? []
    return HttpResponse.json({
      id: Number(params.id),
      title: 'Break-in Attempt',
      description: 'Suspicious activity',
      status: 'open',
      severity: 'critical',
      alert_ids: [1, 2, ...ids],
      camera_ids: [1],
      alert_count: 2 + ids.length,
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      closed_at: null,
    })
  }),

  // ALPR
  http.get('/api/alpr/reads', () => {
    return HttpResponse.json([
      { id: 1, camera_id: 1, plate_text: 'ABC123', confidence: 0.95, direction: 'entry', thumbnail_path: null, created_at: new Date().toISOString() },
      { id: 2, camera_id: 1, plate_text: 'XYZ789', confidence: 0.90, direction: 'exit', thumbnail_path: null, created_at: new Date().toISOString() },
    ])
  }),

  http.get('/api/alpr/stats', () => {
    return HttpResponse.json({ total_reads_today: 42, unique_plates_today: 15, total_reads_week: 280, voi_matches_today: 2 })
  }),

  http.get('/api/alpr/voi', () => {
    return HttpResponse.json([
      { id: 1, plate_text: 'STOLEN1', label: 'Stolen vehicle', alert_on_sight: true, notes: null, created_at: new Date().toISOString() },
    ])
  }),

  http.post('/api/alpr/voi', () => {
    return HttpResponse.json(
      { id: 2, plate_text: 'NEW123', label: 'Suspect', alert_on_sight: true, notes: null, created_at: new Date().toISOString() },
      { status: 201 },
    )
  }),

  http.delete('/api/alpr/voi/:id', () => {
    return new HttpResponse(null, { status: 204 })
  }),

  // Digest
  http.get('/api/digest', () => {
    return HttpResponse.json({
      period_hours: 24, generated_at: new Date().toISOString(), total_alerts: 15,
      unreviewed_alerts: 3, alerts_by_severity: { critical: 2, high: 5 },
      alerts_by_type: { intrusion: 7, person: 8 }, alerts_by_camera: {},
      busiest_hour: { hour: 14, count: 6 }, total_cameras: 2,
    })
  }),

  http.get('/api/digest/preview/text', () => {
    return HttpResponse.json({ text: 'Sentinel Daily Digest Summary' })
  }),

  // Heatmap
  http.get('/api/heatmap/:id', () => {
    const grid = Array(20).fill(null).map(() => Array(20).fill(0))
    return HttpResponse.json({
      camera_id: 1, grid_rows: 20, grid_cols: 20, grid_data: grid,
      total_detections: 0, source: 'live',
    })
  }),

  // Search
  http.get('/api/search', () => {
    return HttpResponse.json([
      { id: 1, camera_id: 1, zone_id: null, alert_type: 'intrusion', severity: 'critical', confidence: 0.95, status: 'new', created_at: new Date().toISOString(), thumbnail_path: null, clip_path: null },
    ])
  }),

  // NL Search
  http.get('/api/nl-search', () => {
    return HttpResponse.json({
      query: 'test', results: [], total_frames_searched: 0, clip_available: false,
    })
  }),

  // Faces (People page)
  http.get('/api/faces/status', () => {
    return HttpResponse.json({
      enabled: true,
      models_ready: true,
      service: 'ready',
      ready: true,
      embedding_model: 'arcface-r100',
      embedding_dim: 512,
      thresholds: { recognized: 0.42, watchlist: 0.5, source: 'unmeasured', note: 'Similarity is not a probability.' },
      onboarding_state: 'active',
      auto_enroll: false,
    })
  }),

  http.get('/api/faces/onboarding', () => {
    return HttpResponse.json({
      onboarding_state: 'active',
      policy: {
        version: '2026-12',
        text: 'Biometric policy text.',
        hash: 'a'.repeat(64),
        acknowledged: true,
        acknowledged_at: '2026-12-01T00:00:00Z',
      },
      site: { id: 1, name: 'Main store', country: 'US', region: 'TX', city: 'Austin', site_type: 'retail' },
      cameras: [],
      auto_enroll: {
        enabled: false,
        attestation_version: 'v1',
        attestation_text: 'Attestation text.',
        daily_cap: 50,
        paused_until: null,
      },
      last_erasure_at: null,
      pending_requests: [],
    })
  }),

  http.get('/api/faces/releases', () => {
    return HttpResponse.json([])
  }),

  http.get('/api/faces/identities', () => {
    return HttpResponse.json([])
  }),

  http.get('/api/faces/sightings', () => {
    return HttpResponse.json([])
  }),

  // Timelapse
  http.get('/api/timelapse', () => {
    return HttpResponse.json([])
  }),

  // Early Warning (/api/patterns)
  http.get('/api/patterns/status', () => {
    return HttpResponse.json({
      kill_switch: false,
      inference: {
        running: true,
        reason: null,
        provider: 'CUDAExecutionProvider',
        model: 'rtmpose-t-body7@a6c2f6a3',
        model_sha256: 'a6c2f6a3',
        breaker: { state: 'closed', opened: 0 },
        last_error: null,
        updated_at: Date.now() / 1000,
      },
      provenance: 'pending_signoff',
      model_id: 'rtmpose-t-body7@a6c2f6a3',
      scorer_version: 'priors-2026-12-15',
      cameras: [
        {
          camera_id: 1,
          name: 'Front Door',
          site_id: 1,
          jurisdiction: 'us',
          enabled: true,
          shadow: false,
          sensitivity: 'standard',
          notice_required: false,
          notice_acknowledged: false,
          dpia_on_file: false,
          in_burst: false,
          patterns: {},
        },
      ],
      calibrations: [],
    })
  }),

  http.get('/api/patterns/events', () => {
    return HttpResponse.json({ events: [], next_before_id: null })
  }),

  http.get('/api/patterns/sites/:siteId/sop', ({ params }) => {
    return HttpResponse.json({
      site_id: Number(params.siteId),
      version: 0,
      stages: {
        early_warning: { text: 'Watch the camera live for 30–60 seconds.', text_html: 'Watch the camera live for 30–60 seconds.', default: true },
        alert: { text: 'On-site staff observe the area and de-escalate if needed.', text_html: 'On-site staff observe the area and de-escalate if needed.', default: true },
        critical: { text: 'After confirming on the live view, follow the site emergency procedure.', text_html: 'After confirming on the live view, follow the site emergency procedure.', default: true },
        welfare: { text: 'Check on the person. Call for medical help if they need it.', text_html: 'Check on the person. Call for medical help if they need it.', default: true },
        info: { text: 'Review when convenient. No action is required.', text_html: 'Review when convenient. No action is required.', default: true },
      },
      footer: 'No action is taken against an individual on this alert alone.',
      footer_editable: false,
      max_bytes: 2048,
      updated_at: null,
    })
  }),

  http.get('/api/patterns/sites/:siteId/sampling', ({ params }) => {
    return HttpResponse.json({
      site_id: Number(params.siteId),
      sampling_opt_in: false,
      dpia_required: false,
      dpia_on_file: false,
      dpia: null,
      samples_stored: 0,
      max_age_days: 30,
      policy_text: null,
    })
  }),

  http.get('/api/patterns/calibration', () => {
    return HttpResponse.json({
      model_id: 'rtmpose-t-body7@a6c2f6a3',
      scorer_version: 'priors-2026-12-15',
      cameras: [],
      calibrations: [],
      last_refit_at: null,
      requirements: {
        min_events: 30,
        min_positives: 10,
        full_min_positives: 100,
        full_min_negatives: 300,
        fairness_min_camera_hours: 24,
      },
      notes: [
        'Feedback on alerts calibrates precision, not recall.',
        'Sampled moments (opt-in) are presumed negatives.',
        'Welfare checks are excluded from alert counts and fairness statistics.',
      ],
    })
  }),
]
