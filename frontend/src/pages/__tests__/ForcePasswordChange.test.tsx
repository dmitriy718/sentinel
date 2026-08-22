import { describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { server } from '../../test/mocks/server'
import ForcePasswordChange from '../ForcePasswordChange'

const mockNavigate = vi.fn()
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom')
  return { ...actual, useNavigate: () => mockNavigate }
})

function renderPage() {
  mockNavigate.mockClear()
  return render(
    <MemoryRouter>
      <ForcePasswordChange />
    </MemoryRouter>,
  )
}

function requiredAccount() {
  server.use(
    http.get('/api/auth/me', () => HttpResponse.json({
      id: 7,
      email: 'temporary@test.com',
      role: 'owner',
      tenant_id: 2,
      is_active: true,
      is_platform_admin: false,
      password_change_required: true,
    })),
  )
}

describe('Mandatory first-login password change', () => {
  it('keeps the dashboard locked until a policy-compliant password is submitted', async () => {
    requiredAccount()
    let body: unknown
    server.use(
      http.post('/api/settings/password/change', async ({ request }) => {
        body = await request.json()
        return HttpResponse.json({ status: 'password_changed' })
      }),
    )
    const user = userEvent.setup()
    renderPage()

    expect(await screen.findByRole('heading', { name: /replace your temporary password/i })).toBeInTheDocument()
    const submit = screen.getByRole('button', { name: /change password and continue/i })
    expect(submit).toBeDisabled()

    await user.type(screen.getByLabelText('Temporary password'), 'Assigned-Edge9!')
    await user.type(screen.getByLabelText('New password'), 'Replacement-Edge8!')
    await user.type(screen.getByLabelText('Confirm new password'), 'Replacement-Edge8!')
    expect(submit).toBeEnabled()
    await user.click(submit)

    await waitFor(() => {
      expect(body).toEqual({
        current_password: 'Assigned-Edge9!',
        new_password: 'Replacement-Edge8!',
      })
      expect(mockNavigate).toHaveBeenCalledWith(
        '/login?password-changed=1',
        { replace: true },
      )
    })
  }, 15000)

  it('enforces the complete shared password policy in the browser', async () => {
    requiredAccount()
    const user = userEvent.setup()
    renderPage()
    await screen.findByRole('heading', { name: /replace your temporary password/i })

    await user.type(screen.getByLabelText('Temporary password'), 'Assigned-Edge9!')
    await user.type(screen.getByLabelText('New password'), 'twelveletters!')
    await user.type(screen.getByLabelText('Confirm new password'), 'twelveletters!')

    expect(screen.getByRole('button', { name: /change password and continue/i })).toBeDisabled()
    expect(screen.getByText('At least 1 uppercase letter')).toHaveClass('text-slate-500')
    expect(screen.getByText('At least 1 number')).toHaveClass('text-slate-500')
  })

  it('redirects an account that has already completed activation', async () => {
    renderPage()
    await waitFor(() => {
      expect(mockNavigate).toHaveBeenCalledWith('/', { replace: true })
    })
  })
})
