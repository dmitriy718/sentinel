import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { ToastProvider } from '@/components/Toast'
import { server } from '../../test/mocks/server'
import Settings from '../Settings'

function renderSettings() {
  return render(
    <MemoryRouter>
      <ToastProvider>
        <Settings />
      </ToastProvider>
    </MemoryRouter>,
  )
}

describe('Settings camera scan', () => {
  it('makes scanning the primary camera action', async () => {
    renderSettings()

    expect(await screen.findByRole('button', { name: /scan for cameras/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /add manually/i })).toBeInTheDocument()
  })

  it('shows detected camera details without requiring manual paths', async () => {
    const user = userEvent.setup()
    renderSettings()

    await user.click(await screen.findByRole('button', { name: /scan for cameras/i }))

    expect(await screen.findByText('Laptop Camera')).toBeInTheDocument()
    expect(screen.getByText('USB · 1280x720 @ 30 FPS · Source 0')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Add Laptop Camera' })).toBeInTheDocument()
  })

  it('adds a scanned camera with discovered settings in one click', async () => {
    let requestBody: unknown
    server.use(
      http.post('/api/cameras', async ({ request }) => {
        requestBody = await request.json()
        return HttpResponse.json({
          id: 9,
          ...(requestBody as object),
          is_enabled: true,
          is_online: false,
        }, { status: 201 })
      }),
      http.get('/api/cameras/9/commissioning', () => HttpResponse.json({
        camera_id: 9,
        status: 'waiting',
        checks: [
          { key: 'first_frame', ready: false, detail: 'Waiting for inference frame' },
        ],
        recommendation: 'Keep Sentinel running while the first frame arrives.',
      })),
    )

    const user = userEvent.setup()
    renderSettings()
    await user.click(await screen.findByRole('button', { name: /scan for cameras/i }))
    await user.click(await screen.findByRole('button', { name: 'Add Laptop Camera' }))

    await waitFor(() => {
      expect(requestBody).toEqual({
        name: 'Laptop Camera',
        source_type: 'usb',
        source_uri: '0',
        resolution: '1280x720',
        fps: 30,
      })
    })
    expect(await screen.findByText('Commissioning Camera')).toBeInTheDocument()
  })
})

describe('Settings About panel', () => {
  it('shows the current host hardware and API version', async () => {
    server.use(
      http.get('/api/settings/account', () => HttpResponse.json({
        tenant_name: 'Sentinel Demo',
        subscription_tier: 'basic',
        storage_quota_gb: 100,
        user_email: 'admin@sentinel.com',
        user_role: 'admin',
        support_contact: 'support@horizonsvc.com',
        support_phone: '864-555-0100',
      })),
      http.get('/api/system/info', () => HttpResponse.json({
        version: '1.3.0',
        hardware_profile: 'Intel Core Ultra 9 275HX · NVIDIA GeForce RTX 5090 Laptop GPU · 64 GB RAM',
        cpu: 'Intel Core Ultra 9 275HX',
        gpu: 'NVIDIA GeForce RTX 5090 Laptop GPU',
        memory_gb: 64,
        operating_system: 'Windows 11',
      })),
    )

    const user = userEvent.setup()
    renderSettings()
    await user.click(screen.getByRole('tab', { name: 'Account' }))

    expect(await screen.findByText('Sentinel by Horizon v1.3.0')).toBeInTheDocument()
    expect(screen.getByText(/Intel Core Ultra 9 275HX.*RTX 5090.*64 GB RAM/)).toBeInTheDocument()
    expect(screen.queryByText('NVIDIA Jetson Orin Nano 8GB')).not.toBeInTheDocument()
  })
})

describe('Settings hardware-aware model recommendation', () => {
  it('recommends a stronger detector for the RTX 5090', async () => {
    const user = userEvent.setup()
    renderSettings()

    await user.click(screen.getByRole('tab', { name: 'System' }))

    expect(await screen.findByText('Hardware-Aware AI')).toBeInTheDocument()
    expect(screen.getByText(/YOLO11 Extra Large/)).toBeInTheDocument()
    expect(screen.getByText(/23\.9 GB VRAM/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /install & apply/i })).toBeEnabled()
  })

  it('saves appliance and tenant changes in separate protected requests', async () => {
    const requestBodies: Array<Record<string, unknown>> = []
    server.use(
      http.put('/api/settings/system', async ({ request }) => {
        requestBodies.push(await request.json() as Record<string, unknown>)
        return HttpResponse.json({
          status: 'applied',
          changes: requestBodies.at(-1),
          restart_required: requestBodies.length === 1,
        })
      }),
    )
    const user = userEvent.setup()
    renderSettings()

    await user.click(screen.getByRole('tab', { name: 'System' }))
    const confidence = await screen.findByLabelText('Confidence Threshold')
    const retention = screen.getByLabelText('Clip Retention (Days)')
    fireEvent.change(confidence, { target: { value: '0.55' } })
    await user.clear(retention)
    await user.type(retention, '45')
    await user.click(screen.getByRole('button', { name: 'Save & Apply' }))

    await waitFor(() => expect(requestBodies).toHaveLength(2))
    expect(requestBodies[0]).toEqual({ confidence_threshold: 0.55 })
    expect(requestBodies[1]).toEqual({ retention_days: 45 })
  })
})

describe('Settings unsaved-change protection', () => {
  it('blocks subsection switching until System changes are saved', async () => {
    const user = userEvent.setup()
    renderSettings()

    await user.click(screen.getByRole('tab', { name: 'System' }))
    const confidence = await screen.findByLabelText('Confidence Threshold')
    fireEvent.change(confidence, { target: { value: '0.55' } })

    expect(await screen.findByText('Unsaved System changes')).toBeInTheDocument()
    await user.click(screen.getByRole('tab', { name: 'Account' }))
    expect(screen.getByText('AI inference and storage configuration')).toBeInTheDocument()
    expect(screen.queryByText('Account Information')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Discard changes' }))
    await user.click(screen.getByRole('tab', { name: 'Account' }))
    expect(await screen.findByText('Account Information')).toBeInTheDocument()
  })

  it('does not silently hide a partially entered manual camera', async () => {
    const user = userEvent.setup()
    renderSettings()

    await user.click(await screen.findByRole('button', { name: /add manually/i }))
    await user.type(screen.getByPlaceholderText('Front Door'), 'Warehouse Door')
    expect(await screen.findByText('Unsaved Cameras changes')).toBeInTheDocument()

    await user.click(screen.getByRole('tab', { name: 'System' }))
    expect(screen.getByDisplayValue('Warehouse Door')).toBeInTheDocument()
    expect(screen.queryByText('AI inference and storage configuration')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    await user.click(screen.getByRole('tab', { name: 'System' }))
    expect(await screen.findByText('AI inference and storage configuration')).toBeInTheDocument()
  })

  it('warns the browser and blocks dashboard links while a subsection is dirty', async () => {
    const user = userEvent.setup()
    renderSettings()
    await user.click(screen.getByRole('tab', { name: 'System' }))
    fireEvent.change(await screen.findByLabelText('Confidence Threshold'), {
      target: { value: '0.55' },
    })
    await screen.findByText('Unsaved System changes')

    const unload = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(unload)
    expect(unload.defaultPrevented).toBe(true)

    const link = document.createElement('a')
    link.href = '/#alerts'
    link.textContent = 'Alerts link'
    document.body.appendChild(link)
    const click = new MouseEvent('click', { bubbles: true, cancelable: true })
    link.dispatchEvent(click)
    expect(click.defaultPrevented).toBe(true)
    link.remove()
  })
})

describe('Settings tab non-401 error states', () => {
  it('renders an alert and Retry button instead of infinite loading in System, Account, and Preferences tabs', async () => {
    let failSystem = true
    let failAccount = true
    let failPrefs = true
    server.use(
      http.get('/api/settings/system', () =>
        failSystem
          ? HttpResponse.json({ detail: 'System unavailable' }, { status: 500 })
          : HttpResponse.json({
              confidence_threshold: 0.4,
              retention_days: 30,
              storage_quota_gb: 100,
              model_name: 'yolov8s',
              precision: 'fp16',
              input_size: 640,
              resource_mode: 'balanced',
              timezone: 'UTC',
              clip_saving: true,
              detect_all: false,
              can_manage_appliance: true,
            }),
      ),
      http.get('/api/settings/account', () =>
        failAccount
          ? HttpResponse.json({ detail: 'Account unavailable' }, { status: 500 })
          : HttpResponse.json({
              tenant_name: 'Acme',
              subscription_tier: 'standard',
              storage_quota_gb: 100,
              user_email: 'owner@acme.test',
              user_role: 'owner',
              support_contact: 'support@horizonsvc.com',
              support_phone: '864-555-0100',
            }),
      ),
      http.get('/api/settings/notification-types', () =>
        failPrefs
          ? HttpResponse.json({ detail: 'Prefs unavailable' }, { status: 500 })
          : HttpResponse.json({
              alert_critical: true,
              alert_high: true,
              alert_medium: false,
              alert_low: false,
              alert_info: false,
              camera_online: false,
              camera_offline: true,
              system_error: true,
              system_warning: false,
              disk_space_low: true,
              gpu_temp_high: true,
              password_changed: true,
              settings_changed: false,
              login_from_new_ip: true,
            }),
      ),
    )

    const user = userEvent.setup()
    renderSettings()

    await user.click(screen.getByRole('tab', { name: 'System' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('System unavailable')
    failSystem = false
    await user.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('AI inference and storage configuration')).toBeInTheDocument()

    await user.click(screen.getByRole('tab', { name: 'Account' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Account unavailable')
    failAccount = false
    await user.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('Account Information')).toBeInTheDocument()

    await user.click(screen.getByRole('tab', { name: 'Alerts' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Prefs unavailable')
    failPrefs = false
    await user.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('Security Alerts')).toBeInTheDocument()
  })
})
