import { describe, it, expect } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { server } from '../../test/mocks/server'
import { ToastProvider } from '../../components/Toast'
import Incidents from '../Incidents'

function renderIncidents() {
  localStorage.setItem('token', 'mock-jwt-token')
  return render(
    <MemoryRouter>
      <ToastProvider>
        <Incidents />
      </ToastProvider>
    </MemoryRouter>,
  )
}

describe('Incidents', () => {
  it('renders page title', () => {
    renderIncidents()
    expect(screen.getByText('Incidents')).toBeInTheDocument()
  })

  it('renders incident list after loading', async () => {
    renderIncidents()
    await waitFor(() => {
      expect(screen.getByText('Break-in Attempt')).toBeInTheDocument()
    })
  })

  it('shows new incident button', () => {
    renderIncidents()
    expect(screen.getByText('New Incident')).toBeInTheDocument()
  })

  it('opens create form on button click', async () => {
    const user = userEvent.setup()
    renderIncidents()
    await user.click(screen.getByText('New Incident'))
    await waitFor(() => {
      expect(screen.getByText('Create Incident')).toBeInTheDocument()
    })
  })

  it('has status filter dropdown', () => {
    renderIncidents()
    expect(screen.getByText('All Statuses')).toBeInTheDocument()
  })

  it('shows empty state when no incidents', async () => {
    server.use(
      http.get('/api/incidents', () => HttpResponse.json({
        items: [],
        total: 0,
        limit: 50,
        offset: 0,
      })),
    )
    renderIncidents()
    await waitFor(() => {
      expect(screen.getByText('No incidents')).toBeInTheDocument()
    })
  })

  it('shows select prompt when no incident selected', async () => {
    renderIncidents()
    await waitFor(() => {
      expect(screen.getByText('Select an incident to view details')).toBeInTheDocument()
    })
  })

  it('displays incident severity badge', async () => {
    renderIncidents()
    await waitFor(() => {
      expect(screen.getByText('critical')).toBeInTheDocument()
    })
  })
})
