import { describe, it, expect } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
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
})
