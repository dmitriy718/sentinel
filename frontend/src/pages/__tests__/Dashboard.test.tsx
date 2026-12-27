import { describe, it, expect, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { server } from '../../test/mocks/server'
import Dashboard from '../Dashboard'

vi.mock('@/components/live/AIVisionPlayer', () => ({
  default: ({ cameraName }: { cameraName: string }) => <div>{cameraName} AI Vision preview</div>,
}))

function renderDashboard() {
  return render(
    <MemoryRouter>
      <Dashboard />
    </MemoryRouter>,
  )
}

describe('Dashboard', () => {
  it('shows loading skeleton initially', () => {
    renderDashboard()
    expect(screen.getByText(/loading system overview/i)).toBeInTheDocument()
  })

  it('renders stat cards after loading', async () => {
    renderDashboard()
    await waitFor(() => {
      expect(screen.getByText('People Inside')).toBeInTheDocument()
    })
    expect(screen.getByText('Alerts Today')).toBeInTheDocument()
    expect(screen.getByText('Cameras Online')).toBeInTheDocument()
  })

  it('renders camera feeds', async () => {
    renderDashboard()
    await waitFor(() => {
      expect(screen.getAllByText('Front Door').length).toBeGreaterThanOrEqual(1)
    })
    expect(screen.getAllByText('Parking Lot').length).toBeGreaterThanOrEqual(1)
  })

  it('renders recent alerts', async () => {
    renderDashboard()
    await waitFor(() => {
      expect(screen.getByText('Recent Activity')).toBeInTheDocument()
    })
  })

  it('shows empty state when no cameras', async () => {
    server.use(
      http.get('/api/cameras', () => HttpResponse.json([])),
    )
    renderDashboard()
    await waitFor(() => {
      expect(screen.getByText('No cameras configured')).toBeInTheDocument()
    })
  })

  it('shows empty state when no alerts', async () => {
    server.use(
      http.get('/api/alerts', () => HttpResponse.json([])),
    )
    renderDashboard()
    await waitFor(() => {
      expect(screen.getByText(/no recent alerts/i)).toBeInTheDocument()
    })
  })

  it('renders parking card when parking capability is ready and data exists', async () => {
    server.use(
      http.get('/api/system/capabilities', () =>
        HttpResponse.json({
          architecture: 'amd64',
          model: 'yolov8s',
          precision: 'fp16',
          model_ready: true,
          capabilities: [
            { key: 'parking', available: true, ready: true, label: 'Parking occupancy', reason: null },
          ],
          profile_templates: ['restricted_area'],
        }),
      ),
    )
    renderDashboard()
    await waitFor(() => {
      expect(screen.getByText('Parking Available')).toBeInTheDocument()
    })
  })

  it('skips parking summary fetch when parking capability is not ready', async () => {
    let parkingCalled = false
    server.use(
      http.get('/api/parking/summary', () => {
        parkingCalled = true
        return HttpResponse.json({ total_spots: 10, occupied: 2, available: 8, verified: 2, unverified: 0 })
      }),
    )
    renderDashboard()
    await waitFor(() => {
      expect(screen.getByText('Exited Today')).toBeInTheDocument()
    })
    expect(parkingCalled).toBe(false)
  })

  it('has view all navigation links', async () => {
    renderDashboard()
    await waitFor(() => {
      const viewAllLinks = screen.getAllByText('View All')
      expect(viewAllLinks.length).toBeGreaterThanOrEqual(1)
    })
  })
})
