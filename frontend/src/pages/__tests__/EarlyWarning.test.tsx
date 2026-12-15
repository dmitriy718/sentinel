import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import axe from 'axe-core'
import { ToastProvider } from '@/components/Toast'
import type { PatternEventSummary } from '@/lib/api'
import { server } from '../../test/mocks/server'
import EarlyWarning from '../EarlyWarning'

async function axeViolations(container: HTMLElement) {
  const results = await axe.run(container, { rules: { 'color-contrast': { enabled: false } } })
  return results.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`)
}

function me(role: 'viewer' | 'admin' | 'owner', id = 1) {
  return http.get('/api/auth/me', () =>
    HttpResponse.json({
      id,
      email: `${role}@test.com`,
      role,
      tenant_id: 1,
      is_active: true,
      is_platform_admin: false,
      password_change_required: false,
    }),
  )
}

function makeStatus(overrides: Record<string, unknown> = {}) {
  return {
    kill_switch: false,
    inference: {
      running: true,
      reason: null,
      provider: 'CUDAExecutionProvider',
      model: 'rtmpose-t-body7@a6c2f6a3',
      model_sha256: 'a6c2f6a3896a4d51',
      breaker: { state: 'closed', opened: 0 },
      last_error: null,
      updated_at: 1797000000,
    },
    provenance: 'pending_signoff',
    model_id: 'rtmpose-t-body7@a6c2f6a3',
    scorer_version: 'priors-2026-12-15',
    cameras: [
      {
        camera_id: 1,
        name: 'North Atrium',
        site_id: 1,
        jurisdiction: 'us',
        enabled: true,
        shadow: false,
        sensitivity: 'standard',
        notice_required: false,
        notice_acknowledged: false,
        dpia_on_file: false,
        in_burst: false,
        patterns: {
          rapid_approach: {
            label: 'Close-proximity rapid approach',
            owner_on: true,
            effective: true,
            enableable: true,
            default_on: true,
            reason_code: null,
            reason: null,
            calibrated: false,
            calibration_stale: false,
            inactive_low_fps: false,
          },
        },
      },
    ],
    calibrations: [
      {
        id: 7,
        site_id: 1,
        pattern: 'contact_impulse',
        kind: 'platt',
        self_approved: true,
        current: true,
        activated_at: '2026-12-15T10:00:00Z',
        n_events: 35,
      },
    ],
    ...overrides,
  }
}

const welfareEventSummary: PatternEventSummary = {
  id: 101,
  camera_id: 1,
  camera_name: 'North Atrium',
  alert_id: 501,
  pattern: 'person_down',
  label: 'Person down — welfare check',
  stage: 'welfare',
  severity: 'high',
  score: 0.78,
  threshold: 0.7,
  calibrated: false,
  shadow: false,
  delayed: false,
  timeline_only: false,
  signals: [
    { name: 'hip_descent_speed', label: 'Fast drop to the ground', level: 'high' },
    { name: 'post_fall_stillness_s', label: 'Not moving after the drop', level: 'medium' },
  ],
  group_size: 1,
  effective_fps: 12.4,
  sop_version: 2,
  escalation_count: 0,
  created_at: '2026-12-15T11:30:00Z',
  has_clip: true,
  clip_url: '/api/patterns/events/101/clip',
  feedback: { mine: null, count: 0 },
}

const weaponEventSummary: PatternEventSummary = {
  id: 102,
  camera_id: 1,
  camera_name: 'North Atrium',
  alert_id: 502,
  pattern: 'weapon_near_hand',
  label: 'Knife-like object near hand',
  stage: 'alert',
  severity: 'high',
  score: 0.72,
  threshold: 0.65,
  calibrated: true,
  shadow: false,
  delayed: false,
  timeline_only: false,
  signals: [
    { name: 'object_wrist_distance', label: 'Object close to a hand', level: 'high' },
  ],
  group_size: 1,
  effective_fps: 10.0,
  sop_version: 2,
  escalation_count: 0,
  created_at: '2026-12-15T11:45:00Z',
  has_clip: false,
  clip_url: null,
  feedback: { mine: null, count: 0 },
}

function makeDetail(summary: PatternEventSummary, extra: Record<string, unknown> = {}) {
  return {
    ...summary,
    model: 'rtmpose-t-body7@a6c2f6a3',
    scorer_version: 'priors-2026-12-15',
    sop: {
      stage: summary.stage,
      text:
        summary.stage === 'welfare'
          ? 'Check on the person. Call for medical help if they need it.'
          : 'On-site staff observe the area and de-escalate if needed.',
      footer: 'No action is taken against an individual on this alert alone.',
      version: 2,
      current_version: 2,
    },
    confirmed_rate: null,
    feedback_entries: [],
    resolved_label: null,
    ...extra,
  }
}

function makeCameraSettings(overrides: Record<string, unknown> = {}) {
  return {
    camera_id: 1,
    camera_name: 'North Atrium',
    site_id: 1,
    jurisdiction: 'eu_uk',
    restricted: true,
    notice_required: true,
    notice_acknowledged: false,
    notice: {
      version: '2026-12-15',
      text: 'Employee monitoring notice (Early Warning). Employees must be given written notice.',
      cite: 'CT Gen. Stat. §31-48d (electronic monitoring incl. video; verify with counsel)',
    },
    eu_notice_text: 'This area is covered by video analysis that flags observable physical events for review by staff.',
    dpia_on_file: false,
    owner: {
      enabled: true,
      shadow: false,
      sensitivity: 'standard',
      patterns: {
        rapid_approach: false,
        contact_impulse: false,
        multi_person_rapid_movement: false,
        person_down: true,
        weapon_near_hand: true,
        crowd_convergence: false,
        extended_dwell: false,
      },
      weapon_classes: { knife: true, scissors: false, baseball_bat: false },
      venue_crowd: false,
    },
    effective: {
      enabled: true,
      shadow: false,
      sensitivity: 'standard',
      patterns: {
        rapid_approach: false,
        contact_impulse: false,
        multi_person_rapid_movement: false,
        person_down: true,
        weapon_near_hand: true,
        crowd_convergence: false,
        extended_dwell: false,
      },
      disabled_reasons: {
        rapid_approach: 'eu_uk_restricted_site',
      },
      venue_crowd: false,
    },
    patterns: {
      rapid_approach: {
        label: 'Close-proximity rapid approach',
        owner_on: false,
        effective: false,
        enableable: false,
        default_on: false,
        reason_code: 'eu_uk_restricted_site',
        reason: 'Not available at workplace, school or unclassified sites in the EU/EEA/UK.',
        calibrated: false,
        calibration_stale: false,
      },
      contact_impulse: {
        label: 'Contact impulse (push or strike)',
        owner_on: false,
        effective: false,
        enableable: false,
        default_on: false,
        reason_code: 'eu_uk_restricted_site',
        reason: 'Not available at workplace, school or unclassified sites in the EU/EEA/UK.',
        calibrated: false,
        calibration_stale: false,
      },
      multi_person_rapid_movement: {
        label: 'Multi-person rapid movement',
        owner_on: false,
        effective: false,
        enableable: false,
        default_on: false,
        reason_code: 'eu_uk_restricted_site',
        reason: 'Not available at workplace, school or unclassified sites in the EU/EEA/UK.',
        calibrated: false,
        calibration_stale: false,
      },
      person_down: {
        label: 'Person down — welfare check',
        owner_on: true,
        effective: true,
        enableable: true,
        default_on: true,
        reason_code: null,
        reason: null,
        calibrated: false,
        calibration_stale: false,
      },
      weapon_near_hand: {
        label: 'Knife-like object near hand',
        owner_on: true,
        effective: true,
        enableable: true,
        default_on: true,
        reason_code: null,
        reason: null,
        calibrated: true,
        calibration_stale: false,
      },
      crowd_convergence: {
        label: 'Convergence/dispersal (tracked people)',
        owner_on: false,
        effective: false,
        enableable: true,
        default_on: false,
        reason_code: 'venue_flag_required',
        reason: 'Turn on the venue crowd option for this camera first.',
        calibrated: false,
        calibration_stale: false,
      },
      extended_dwell: {
        label: 'Extended dwell (owner zones)',
        owner_on: false,
        effective: false,
        enableable: true,
        default_on: false,
        reason_code: 'dwell_zones_required',
        reason: 'Draw at least one dwell zone on this camera first.',
        calibrated: false,
        calibration_stale: false,
      },
    },
    sensitivities: ['low', 'standard', 'high'],
    shadow_pilot_suggested: true,
    updated_at: null,
    updated_by: null,
    ...overrides,
  }
}

function renderEarlyWarning() {
  return render(
    <MemoryRouter>
      <ToastProvider>
        <EarlyWarning />
      </ToastProvider>
    </MemoryRouter>,
  )
}

describe('EarlyWarning dashboard', () => {
  it('renders read-only status, non-shadow events, clip player, signals, and SOPs for a viewer without management controls', async () => {
    server.use(
      me('viewer', 9),
      http.get('/api/patterns/status', () => HttpResponse.json(makeStatus())),
      http.get('/api/patterns/events', () => HttpResponse.json({ events: [welfareEventSummary], next_before_id: null })),
      http.get('/api/patterns/events/101', () => HttpResponse.json(makeDetail(welfareEventSummary))),
    )

    const { container } = renderEarlyWarning()

    // Status header
    expect(await screen.findByTestId('provenance-notice')).toHaveTextContent('pending_signoff')
    expect(screen.getByTestId('inference-status-card')).toHaveTextContent('CUDAExecutionProvider')
    expect(screen.getByTestId('calibrations-summary-card')).toHaveTextContent('Self-approved')

    // Viewer does not see Camera Settings tab or shadow mode filter
    expect(screen.queryByRole('tab', { name: /Camera Settings/i })).toBeNull()
    expect(screen.queryByLabelText('Mode')).toBeNull()

    // Event detail shows clip player, distinct non-red welfare badge, decimal score (no %), SOP + fixed footer, Watch live link
    const detailPanel = await screen.findByTestId('event-detail-panel')
    const welfareBadges = within(detailPanel).getAllByText('Welfare check')
    expect(welfareBadges[0].closest('[data-stage="welfare"]')?.className).toContain('teal')
    expect(welfareBadges[0].closest('[data-stage="welfare"]')?.className).not.toContain('red')

    const video = detailPanel.querySelector('video')
    expect(video).not.toBeNull()
    expect(video?.getAttribute('src')).toBe('/api/patterns/events/101/clip')
    expect(within(detailPanel).getByRole('link', { name: /Watch live/i })).toHaveAttribute('href', '/live?camera_id=1')
    expect(within(detailPanel).getByText('Fast drop to the ground')).toBeInTheDocument()
    expect(within(detailPanel).getByTestId('sop-fixed-footer')).toHaveTextContent(
      'No action is taken against an individual on this alert alone.',
    )
    expect(within(detailPanel).getByTestId('viewer-feedback-note')).toBeInTheDocument()

    // Viewer can switch to Site SOPs tab via keyboard ArrowRight and view playbooks read-only
    const eventsTab = screen.getByRole('tab', { name: /Events Queue/i })
    eventsTab.focus()
    fireEvent.keyDown(eventsTab.parentElement!, { key: 'ArrowRight' })
    expect(screen.getByRole('tab', { name: /Site SOPs/i })).toHaveAttribute('aria-selected', 'true')
    expect(await screen.findByText('Watch the camera live for 30–60 seconds.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Save site SOPs/i })).toBeNull()
    expect(screen.getByTestId('viewer-governance-note')).toBeInTheDocument()

    expect(await axeViolations(container)).toEqual([])
  })

  it('enforces welfare vs general feedback reason-code enums with zero free-text inputs and shows confirmed rate ONLY when calibrated', async () => {
    const feedbackCalls: Array<{ id: number; body: unknown }> = []
    server.use(
      me('owner', 1),
      http.get('/api/patterns/status', () => HttpResponse.json(makeStatus())),
      http.get('/api/patterns/events', () =>
        HttpResponse.json({ events: [welfareEventSummary, weaponEventSummary], next_before_id: null }),
      ),
      http.get('/api/patterns/events/101', () => HttpResponse.json(makeDetail(welfareEventSummary, { confirmed_rate: null }))),
      http.get('/api/patterns/events/102', () =>
        HttpResponse.json(
          makeDetail(weaponEventSummary, {
            confirmed_rate: {
              text: '≈62% of similar alerts were confirmed',
              n: 40,
              date: '2026-12-15T10:00:00Z',
            },
          }),
        ),
      ),
      http.post('/api/patterns/events/:id/feedback', async ({ params, request }) => {
        const body = await request.json()
        feedbackCalls.push({ id: Number(params.id), body })
        return HttpResponse.json({
          event_id: Number(params.id),
          ...(body as Record<string, unknown>),
          reviewer_role: 'owner',
          resolved_label: (body as { label: string }).label,
        })
      }),
    )

    const user = userEvent.setup()
    renderEarlyWarning()

    // 1. Welfare event (101) is selected initially: no confirmed_rate banner, welfare reason codes ONLY, zero text inputs
    const detailPanel = await screen.findByTestId('event-detail-panel')
    expect(within(detailPanel).queryByTestId('event-confirmed-rate')).toBeNull()

    const feedbackBox = within(detailPanel).getByTestId('event-feedback-section')
    expect(feedbackBox.querySelectorAll('input, textarea').length).toBe(0)
    expect(within(feedbackBox).getByRole('button', { name: 'Person okay' })).toBeInTheDocument()
    expect(within(feedbackBox).getByRole('button', { name: 'Assistance given' })).toBeInTheDocument()
    expect(within(feedbackBox).getByRole('button', { name: 'Exclusion zone needed' })).toBeInTheDocument()
    expect(within(feedbackBox).queryByRole('button', { name: 'Play' })).toBeNull()

    await user.click(within(feedbackBox).getByRole('button', { name: /Benign activity/i }))
    await user.click(within(feedbackBox).getByRole('button', { name: 'Person okay' }))
    await user.click(within(feedbackBox).getByRole('button', { name: /Save feedback/i }))

    await waitFor(() =>
      expect(feedbackCalls[0]).toEqual({
        id: 101,
        body: { label: 'false_benign', reason_code: 'person_ok' },
      }),
    )

    // 2. Switch to Knife-like object near hand event (102): has active calibration confirmed_rate + general reason codes ONLY
    const queueButtons = screen.getAllByRole('button', { name: /Knife-like object near hand/i })
    await user.click(queueButtons[0])

    expect(await screen.findByTestId('event-confirmed-rate')).toHaveTextContent(
      '≈62% of similar alerts here were confirmed (N=40, calibrated 2026-12-15)',
    )
    const updatedFeedback = screen.getByTestId('event-feedback-section')
    expect(within(updatedFeedback).getByRole('button', { name: 'Play' })).toBeInTheDocument()
    expect(within(updatedFeedback).getByRole('button', { name: 'Staff activity' })).toBeInTheDocument()
    expect(within(updatedFeedback).queryByRole('button', { name: 'Person okay' })).toBeNull()
  })

  it('gates strict owner-only actions (notice-ack, DPIA upload, calibration approve/reject/rollback) for admins while allowing owner execution', async () => {
    let currentSettings = makeCameraSettings()
    let noticeAckPayload: unknown = null
    let putSettingsPayload: unknown = null
    let sopPayload: unknown = null
    let samplingPayload: unknown = null
    let dpiaUploaded = false
    let approvedId: number | null = null
    let rolledBackId: number | null = null

    const calibrationData = () => ({
      model_id: 'rtmpose-t-body7@a6c2f6a3',
      scorer_version: 'priors-2026-12-15',
      last_refit_at: '2026-12-15T10:00:00Z',
      requirements: {
        min_events: 30,
        min_positives: 10,
        full_min_positives: 100,
        full_min_negatives: 300,
        fairness_min_camera_hours: 24,
      },
      notes: ['Feedback on alerts calibrates precision, not recall.'],
      cameras: [
        {
          camera_id: 1,
          camera_name: 'North Atrium',
          n_labeled: 14,
          precision: 0.214,
          false_alerts_per_camera_day: 3.4,
          alert_events_7d: 22,
          noisy_camera_suggestion: true,
          fairness: { eligible: true, flag: true, z: 2.84, p: 0.0045, events: 22, exposure_hours: 72, expected: 11.2 },
        },
      ],
      calibrations: [
        {
          id: 21,
          site_id: 1,
          pattern: 'rapid_approach',
          label: 'Close-proximity rapid approach',
          kind: 'platt',
          status: 'proposed',
          n_events: 32,
          n_pos: 12,
          n_neg: 20,
          bias: -0.2,
          scale: 1.1,
          weights: null,
          model: 'rtmpose-t-body7@a6c2f6a3',
          scorer_version: 'priors-2026-12-15',
          current: true,
          proposed_by: 2,
          approved_by: null,
          self_approved: false,
          created_at: '2026-12-15T09:00:00Z',
          activated_at: null,
        },
        {
          id: 22,
          site_id: 1,
          pattern: 'contact_impulse',
          label: 'Contact impulse (push or strike)',
          kind: 'platt',
          status: 'active',
          n_events: 40,
          n_pos: 28,
          n_neg: 12,
          bias: -0.1,
          scale: 1.05,
          weights: null,
          model: 'rtmpose-t-body7@a6c2f6a3',
          scorer_version: 'priors-2026-12-15',
          current: true,
          proposed_by: 1,
          approved_by: 1,
          self_approved: true,
          created_at: '2026-12-14T09:00:00Z',
          activated_at: '2026-12-15T10:00:00Z',
        },
      ],
    })

    server.use(
      me('admin', 2),
      http.get('/api/patterns/status', () => HttpResponse.json(makeStatus())),
      http.get('/api/patterns/cameras/1/settings', () => HttpResponse.json(currentSettings)),
      http.put('/api/patterns/cameras/1/settings', async ({ request }) => {
        putSettingsPayload = await request.json()
        currentSettings = {
          ...currentSettings,
          shadow_pilot_suggested: false,
          owner: { ...currentSettings.owner, ...(putSettingsPayload as Record<string, unknown>) },
        }
        return HttpResponse.json(currentSettings)
      }),
      http.post('/api/patterns/cameras/1/notice-ack', async ({ request }) => {
        noticeAckPayload = await request.json()
        currentSettings = { ...currentSettings, notice_acknowledged: true }
        return HttpResponse.json(currentSettings)
      }),
      http.put('/api/patterns/sites/1/sop', async ({ request }) => {
        sopPayload = await request.json()
        return HttpResponse.json({
          site_id: 1,
          version: 1,
          stages: {
            early_warning: { text: 'Observe live for 45 seconds.', text_html: 'Observe live for 45 seconds.', default: false },
            alert: { text: 'On-site staff observe the area and de-escalate if needed.', text_html: '', default: true },
            critical: { text: 'After confirming on the live view, follow the site emergency procedure.', text_html: '', default: true },
            welfare: { text: 'Check on the person. Call for medical help if they need it.', text_html: '', default: true },
            info: { text: 'Review when convenient. No action is required.', text_html: '', default: true },
          },
          footer: 'No action is taken against an individual on this alert alone.',
          footer_editable: false,
          max_bytes: 2048,
          updated_at: '2026-12-15T12:00:00Z',
        })
      }),
      http.put('/api/patterns/sites/1/sampling', async ({ request }) => {
        samplingPayload = await request.json()
        return HttpResponse.json({
          site_id: 1,
          sampling_opt_in: true,
          dpia_required: false,
          dpia_on_file: dpiaUploaded,
          dpia: dpiaUploaded
            ? { id: 3, site_id: 1, sha256: 'ab'.repeat(32), size: 4096, uploaded_by: 1, uploaded_at: '2026-12-15T12:00:00Z' }
            : null,
          samples_stored: 12,
          max_age_days: 30,
          policy_text: 'Derived movement measurements from randomly sampled moments are kept for up to 30 days.',
        })
      }),
      http.post('/api/patterns/sites/1/dpia', () => {
        dpiaUploaded = true
        return HttpResponse.json(
          { id: 3, site_id: 1, sha256: 'ab'.repeat(32), size: 4096, uploaded_by: 1, uploaded_at: '2026-12-15T12:00:00Z' },
          { status: 201 },
        )
      }),
      http.get('/api/patterns/calibration', () => HttpResponse.json(calibrationData())),
      http.post('/api/patterns/calibration/:id/approve', ({ params }) => {
        approvedId = Number(params.id)
        return HttpResponse.json({ ...calibrationData().calibrations[0], status: 'active' })
      }),
      http.post('/api/patterns/calibration/:id/rollback', ({ params }) => {
        rolledBackId = Number(params.id)
        return HttpResponse.json({ ...calibrationData().calibrations[1], status: 'rolled_back' })
      }),
    )

    const user = userEvent.setup()
    const { unmount } = renderEarlyWarning()

    // --- ADMIN SESSION ---
    await user.click(await screen.findByRole('tab', { name: /Camera Settings/i }))
    expect(await screen.findByTestId('shadow-pilot-banner')).toBeInTheDocument()
    expect(screen.getByTestId('eu-notice-card')).toHaveTextContent('observable physical events')
    expect(screen.getByTestId('pattern-reason-rapid_approach')).toHaveTextContent('EU/EEA/UK')

    // Admin cannot acknowledge employee-monitoring notice
    expect(screen.getByRole('button', { name: /Acknowledge employee-monitoring notice/i })).toBeDisabled()
    expect(screen.getByTestId('notice-owner-only')).toBeInTheDocument()

    // Admin CAN start 7-day shadow pilot
    await user.click(screen.getByRole('button', { name: /Start 7-day shadow pilot/i }))
    await waitFor(() => expect(putSettingsPayload).toEqual({ enabled: true, shadow: true }))

    // Switch to Governance tab as admin
    await user.click(screen.getByRole('tab', { name: /Site SOPs, Calibration & DPIA/i }))
    expect(await screen.findByTestId('dpia-owner-only')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Upload DPIA PDF/i })).toBeDisabled()
    expect(screen.getByTestId('calibration-owner-only')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^Approve$/i })).toBeDisabled()
    expect(screen.getByRole('button', { name: /^Reject$/i })).toBeDisabled()
    expect(screen.getByRole('button', { name: /^Roll back$/i })).toBeDisabled()

    // Fairness & noisy-camera flags + active-only confirmed-rate banner
    expect(screen.getByTestId('fairness-flag-1')).toHaveTextContent('Rate deviation')
    expect(screen.getByTestId('noisy-camera-1')).toHaveTextContent('Noisy camera')
    expect(screen.queryByTestId('calibration-confirmed-banner-21')).toBeNull() // proposed -> no confirmed banner
    expect(screen.getByTestId('calibration-confirmed-banner-22')).toHaveTextContent(
      '≈70% of similar alerts here were confirmed (N=40, calibrated 2026-12-15)',
    )

    // Admin CAN edit SOPs and toggle 30-day scalar sampling
    const ewSopInput = screen.getByLabelText(/Early warning playbook/i)
    await user.clear(ewSopInput)
    await user.type(ewSopInput, 'Observe live for 45 seconds.')
    await user.click(screen.getByRole('button', { name: /Save site SOPs/i }))
    await waitFor(() =>
      expect(sopPayload).toMatchObject({
        stages: expect.objectContaining({ early_warning: 'Observe live for 45 seconds.' }),
      }),
    )

    await user.click(screen.getByLabelText(/30-day scalar calibration sampling/i))
    await waitFor(() => expect(samplingPayload).toEqual({ opt_in: true }))

    unmount()

    // --- OWNER SESSION ---
    server.use(me('owner', 1))
    renderEarlyWarning()

    await user.click(await screen.findByRole('tab', { name: /Camera Settings/i }))
    const ackBtn = await screen.findByRole('button', { name: /Acknowledge employee-monitoring notice/i })
    expect(ackBtn).toBeEnabled()
    await user.click(ackBtn)
    await waitFor(() => expect(noticeAckPayload).toEqual({ notice_version: '2026-12-15' }))

    await user.click(screen.getByRole('tab', { name: /Site SOPs, Calibration & DPIA/i }))
    const fileInput = await screen.findByLabelText(/Upload new DPIA PDF/i)
    const pdfFile = new File(['%PDF-1.4 test dpia'], 'site-dpia.pdf', { type: 'application/pdf' })
    await user.upload(fileInput, pdfFile)
    await user.click(screen.getByRole('button', { name: /Upload DPIA PDF/i }))
    await waitFor(() => expect(dpiaUploaded).toBe(true))

    await user.click(screen.getByRole('button', { name: /^Approve$/i }))
    await waitFor(() => expect(approvedId).toBe(21))

    await user.click(screen.getByRole('button', { name: /^Roll back$/i }))
    await waitFor(() => expect(rolledBackId).toBe(22))
  })
})
