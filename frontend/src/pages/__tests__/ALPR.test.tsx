import { describe, it, expect } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import ALPR from '../ALPR'

function renderALPR() {
  localStorage.setItem('token', 'mock-jwt-token')
  return render(
    <MemoryRouter>
      <ALPR />
    </MemoryRouter>,
  )
}

describe('ALPR', () => {
  it('renders page title', async () => {
    renderALPR()
    await waitFor(() => {
      expect(screen.getByText('License Plates')).toBeInTheDocument()
    })
  })

  it('displays plate reads', async () => {
    renderALPR()
    await waitFor(() => {
      expect(screen.getByText('ABC123')).toBeInTheDocument()
    })
    expect(screen.getByText('XYZ789')).toBeInTheDocument()
  })

  it('renders stats cards', async () => {
    renderALPR()
    await waitFor(() => {
      expect(screen.getByText('Reads Today')).toBeInTheDocument()
    })
    expect(screen.getByText('Unique Plates')).toBeInTheDocument()
    expect(screen.getByText('This Week')).toBeInTheDocument()
    expect(screen.getByText('VOI Matches')).toBeInTheDocument()
  })

  it('displays VOI list', async () => {
    renderALPR()
    await waitFor(() => {
      expect(screen.getByText('STOLEN1')).toBeInTheDocument()
    })
  })

  it('has search input', async () => {
    renderALPR()
    await waitFor(() => {
      expect(screen.getByPlaceholderText('Search plates...')).toBeInTheDocument()
    })
  })
})
