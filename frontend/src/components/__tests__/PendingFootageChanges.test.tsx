import { describe, expect, it } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { ToastProvider } from '@/components/Toast'
import { server } from '../../test/mocks/server'
import { PendingFootageChanges } from '../PendingFootageChanges'

const pending = {
  id: 7,
  action: 'tenant.wipe_footage',
  description: 'Delete all tenant footage and data',
  params: {},
  status: 'pending',
  requested_by: 1,
  required_approvals: 2,
  approved_by: [1],
  created_at: '2026-12-13T00:00:00Z',
  expires_at: '2026-12-16T00:00:00Z',
  approved_at: null,
  execute_after: null,
  resolved_at: null,
  result: null,
  failure_reason: null,
}

function renderCard() {
  return render(
    <ToastProvider>
      <PendingFootageChanges />
    </ToastProvider>,
  )
}

describe('PendingFootageChanges', () => {
  it('lets a second owner approve a pending change', async () => {
    let approved = false
    server.use(
      http.get('/api/footage/changes', () =>
        HttpResponse.json({
          can_approve: true,
          owner_count: 2,
          approvals_required: 2,
          requests: [approved ? { ...pending, status: 'approved', approved_by: [1, 2] } : pending],
        }),
      ),
      http.post('/api/footage/changes/7/approve', () => {
        approved = true
        return HttpResponse.json({ ...pending, status: 'approved', approved_by: [1, 2] })
      }),
    )
    const user = userEvent.setup()
    renderCard()

    expect(await screen.findByText('Delete all tenant footage and data')).toBeInTheDocument()
    expect(screen.getByText(/two different owners must approve/i)).toBeInTheDocument()
    expect(screen.getByText(/Approvals 1\/2/)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /approve/i }))
    await waitFor(() => expect(screen.getByText(/Approvals 2\/2/)).toBeInTheDocument())
  })

  it('shows requests read-only to users who cannot approve', async () => {
    server.use(
      http.get('/api/footage/changes', () =>
        HttpResponse.json({ can_approve: false, owner_count: 2, approvals_required: 2, requests: [pending] }),
      ),
    )
    renderCard()
    expect(await screen.findByText('Delete all tenant footage and data')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /approve/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /reject/i })).not.toBeInTheDocument()
  })

  it('lets owners request adding another owner', async () => {
    let promoted = 0
    server.use(
      http.get('/api/footage/changes', () =>
        HttpResponse.json({ can_approve: true, owner_count: 1, approvals_required: 1, requests: [] }),
      ),
      http.get('/api/footage/owners', () =>
        HttpResponse.json({
          users: [
            { id: 1, email: 'owner@test.com', role: 'owner', is_owner: true },
            { id: 2, email: 'manager@test.com', role: 'admin', is_owner: false },
          ],
        }),
      ),
      http.post('/api/footage/owners/2/promote', () => {
        promoted += 1
        return HttpResponse.json({ user_id: 2, role: 'owner' })
      }),
    )
    const user = userEvent.setup()
    renderCard()
    expect(await screen.findByText('manager@test.com')).toBeInTheDocument()
    // The only owner cannot remove themselves.
    expect(screen.getByRole('button', { name: /remove owner/i })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: /make owner/i }))
    await waitFor(() => expect(promoted).toBe(1))
  })
})
