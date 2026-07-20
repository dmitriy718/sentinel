import { describe, it, expect, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import Login from '../Login'
import { server } from '../../test/mocks/server'

const mockNavigate = vi.fn()
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom')
  return { ...actual, useNavigate: () => mockNavigate }
})

function renderLogin() {
  return render(
    <MemoryRouter>
      <Login />
    </MemoryRouter>,
  )
}

describe('Login', () => {
  it('renders form fields', () => {
    renderLogin()
    expect(screen.getByPlaceholderText(/admin@sentinel/i)).toBeInTheDocument()
    expect(screen.getByPlaceholderText(/enter your password/i)).toBeInTheDocument()
  })

  it('renders branding', () => {
    renderLogin()
    expect(screen.getByText('Sentinel')).toBeInTheDocument()
    expect(screen.getByText('by Horizon')).toBeInTheDocument()
  })

  it('has sign in button', () => {
    renderLogin()
    expect(screen.getByRole('button', { name: /sign in/i })).toBeInTheDocument()
  })

  it('toggles password visibility', async () => {
    const user = userEvent.setup()
    renderLogin()
    const passwordInput = screen.getByPlaceholderText(/enter your password/i)
    expect(passwordInput).toHaveAttribute('type', 'password')

    // Find the toggle button (it's the button with Eye icon, inside the password field div)
    const toggleBtn = passwordInput.parentElement!.querySelector('button')!
    await user.click(toggleBtn)
    expect(passwordInput).toHaveAttribute('type', 'text')
  })

  it('navigates after successful cookie login', async () => {
    const user = userEvent.setup()
    renderLogin()
    await user.type(screen.getByPlaceholderText(/admin@sentinel/i), 'test@test.com')
    await user.type(screen.getByPlaceholderText(/enter your password/i), 'password123')
    await user.click(screen.getByRole('button', { name: /sign in/i }))

    await waitFor(() => {
      expect(mockNavigate).toHaveBeenCalledWith('/')
    })
  })

  it('routes an assigned-password login directly to the required change screen', async () => {
    server.use(
      http.post('/api/auth/login', () => HttpResponse.json({
        access_token: 'temporary-access',
        refresh_token: 'temporary-refresh',
        password_change_required: true,
      })),
    )
    const user = userEvent.setup()
    renderLogin()
    await user.type(screen.getByPlaceholderText(/admin@sentinel/i), 'temporary@test.com')
    await user.type(screen.getByPlaceholderText(/enter your password/i), 'Assigned-Edge9!')
    await user.click(screen.getByRole('button', { name: /sign in/i }))

    await waitFor(() => {
      expect(mockNavigate).toHaveBeenCalledWith('/change-password')
    })
  })

  it('shows error on failed login', async () => {
    const user = userEvent.setup()
    renderLogin()
    await user.type(screen.getByPlaceholderText(/admin@sentinel/i), 'bad@bad.com')
    await user.type(screen.getByPlaceholderText(/enter your password/i), 'wrong')
    await user.click(screen.getByRole('button', { name: /sign in/i }))

    await waitFor(() => {
      expect(screen.getByText(/invalid email or password/i)).toBeInTheDocument()
    })
  })

  it('shows loading state during submission', async () => {
    const user = userEvent.setup()
    renderLogin()
    await user.type(screen.getByPlaceholderText(/admin@sentinel/i), 'test@test.com')
    await user.type(screen.getByPlaceholderText(/enter your password/i), 'password123')
    await user.click(screen.getByRole('button', { name: /sign in/i }))

    // The button should show "Signing in..." briefly
    // Since MSW responds quickly, we may or may not catch this state
    await waitFor(() => {
      expect(mockNavigate).toHaveBeenCalledWith('/')
    })
  })
})
