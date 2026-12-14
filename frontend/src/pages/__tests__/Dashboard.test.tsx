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
  localStorage.setItem('token', 'mock-jwt-token')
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

  it('renders parking card when data exists', async () => {
    renderDashboard()
    await waitFor(() => {
      expect(screen.getByText('Parking Available')).toBeInTheDocument()
    })
  })

  it('has view all navigation links', async () => {
    renderDashboard()
    await waitFor(() => {
      const viewAllLinks = screen.getAllByText('View All')
      expect(viewAllLinks.length).toBeGreaterThanOrEqual(1)
    })
  })
})
