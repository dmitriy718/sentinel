import { describe, it, expect } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { server } from '../../test/mocks/server'
import Alerts from '../Alerts'

function renderAlerts() {
  localStorage.setItem('token', 'mock-jwt-token')
  return render(
    <MemoryRouter>
      <Alerts />
    </MemoryRouter>,
  )
}

describe('Alerts', () => {
  it('renders page title', async () => {
    renderAlerts()
    expect(screen.getByText('Alerts')).toBeInTheDocument()
  })

  it('renders alert list after loading', async () => {
    renderAlerts()
    await waitFor(() => {
      expect(screen.getByText('3 alerts found')).toBeInTheDocument()
    })
  })

  it('has severity filter buttons', async () => {
    renderAlerts()
    await waitFor(() => {
      expect(screen.getByText('All')).toBeInTheDocument()
    })
    expect(screen.getByText('Critical')).toBeInTheDocument()
    expect(screen.getByText('High')).toBeInTheDocument()
    expect(screen.getByText('Medium')).toBeInTheDocument()
    expect(screen.getByText('Low')).toBeInTheDocument()
  })

  it('has camera filter dropdown', async () => {
    renderAlerts()
    await waitFor(() => {
      expect(screen.getByText('All Cameras')).toBeInTheDocument()
    })
  })

  it('shows empty state when no alerts', async () => {
    server.use(
      http.get('/api/alerts', () => HttpResponse.json([])),
    )
    renderAlerts()
    await waitFor(() => {
      expect(screen.getByText('No alerts found')).toBeInTheDocument()
    })
  })

  it('shows select-alert prompt initially', async () => {
    renderAlerts()
    await waitFor(() => {
      expect(screen.getByText('Select an alert to view details')).toBeInTheDocument()
    })
  })

  it('renders alert types from API', async () => {
    renderAlerts()
    await waitFor(() => {
      expect(screen.getByText('intrusion')).toBeInTheDocument()
    })
  })

  it('displays alert severity badges', async () => {
    renderAlerts()
    await waitFor(() => {
      expect(screen.getByText('critical')).toBeInTheDocument()
    })
  })

  it('renders pattern:* alerts with catalog display labels, non-red welfare badge, decimal event scores, and SOP footer', async () => {
    const patternWelfare = {
      id: 91,
      camera_id: 1,
      zone_id: null,
      alert_type: 'pattern:person_down',
      severity: 'high',
      confidence: 0.78,
      status: 'new',
      created_at: new Date().toISOString(),
      thumbnail_path: null,
      clip_path: null,
    }
    const patternWeapon = {
      id: 92,
      camera_id: 1,
      zone_id: null,
      alert_type: 'pattern:weapon_near_hand',
      severity: 'high',
      confidence: 0.69,
      status: 'new',
      created_at: new Date().toISOString(),
      thumbnail_path: null,
      clip_path: null,
    }
    server.use(
      http.get('/api/alerts', () => HttpResponse.json([patternWelfare, patternWeapon])),
      http.get('/api/alerts/91', () => HttpResponse.json(patternWelfare)),
    )

    const user = userEvent.setup()
    renderAlerts()

    expect(await screen.findByText('Person down — welfare check')).toBeInTheDocument()
    expect(screen.getByText('Knife-like object near hand')).toBeInTheDocument()
    expect(screen.getByText('score 0.78 (uncalibrated)')).toBeInTheDocument()
    expect(screen.queryByText(/78%/)).toBeNull()

    const welfareChip = screen.getByText('Welfare check').closest('[data-stage="welfare"]')
    expect(welfareChip).not.toBeNull()
    expect(welfareChip?.className).toContain('teal')

    await user.click(screen.getByRole('button', { name: /Person down — welfare check/i }))
    expect(await screen.findByText('No action is taken against an individual on this alert alone.')).toBeInTheDocument()
  })
})
