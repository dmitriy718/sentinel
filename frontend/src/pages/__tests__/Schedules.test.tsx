import { describe, it, expect } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { server } from '../../test/mocks/server'
import Schedules from '../Schedules'

function renderSchedules() {
  localStorage.setItem('token', 'mock-jwt-token')
  return render(
    <MemoryRouter>
      <Schedules />
    </MemoryRouter>,
  )
}

describe('Schedules', () => {
  it('renders page title', async () => {
    renderSchedules()
    await waitFor(() => {
      expect(screen.getByText('Scheduled Profiles')).toBeInTheDocument()
    })
  })

  it('renders schedule list after loading', async () => {
    renderSchedules()
    await waitFor(() => {
      expect(screen.getByText('08:00 – 18:00')).toBeInTheDocument()
    })
  })

  it('shows add schedule button', async () => {
    renderSchedules()
    await waitFor(() => {
      expect(screen.getByText('Add Schedule')).toBeInTheDocument()
    })
  })

  it('shows empty state when no schedules', async () => {
    server.use(
      http.get('/api/schedules', () => HttpResponse.json([])),
    )
    renderSchedules()
    await waitFor(() => {
      expect(screen.getByText('No schedules configured')).toBeInTheDocument()
    })
  })

  it('displays profile name and camera name', async () => {
    renderSchedules()
    await waitFor(() => {
      expect(screen.getByText('Daytime')).toBeInTheDocument()
    })
    expect(screen.getByText('Front Door')).toBeInTheDocument()
  })
})
