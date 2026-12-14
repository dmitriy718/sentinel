import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { ToastProvider } from '@/components/Toast'
import { server } from '../../test/mocks/server'
import People from '../People'

const POLICY_HASH = 'b'.repeat(64)
const FUTURE = '2031-01-01T00:00:00Z'

async function hexDigest(text: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))
  return Array.from(new Uint8Array(digest)).map((b) => b.toString(16).padStart(2, '0')).join('')
}

function me(role: string, id = 1) {
  return http.get('/api/auth/me', () =>
    HttpResponse.json({
      id, email: `${role}@test.com`, role, tenant_id: 1, is_active: true,
      is_platform_admin: false, password_change_required: false,
    }),
  )
}

const camera = {
  id: 1,
  name: 'Front door',
  audience: 'public_facing',
  face_recognition_enabled: false,
  gate: { open: false, reason: 'Waiting: camera is public-facing', hint: 'Classify the camera audience.' },
  auto_enroll: { active: false, reason: 'Automatic enrollment is off' },
}

function onboarding(overrides: Record<string, unknown> = {}) {
  return {
    onboarding_state: 'active',
    policy: { version: '2026-12', text: 'Sentinel biometric policy.', hash: POLICY_HASH, acknowledged: true,
      acknowledged_at: '2026-12-01T00:00:00Z' },
    site: { id: 1, name: 'Main store', country: 'US', region: 'TX', city: 'Austin', site_type: 'retail' },
    cameras: [camera],
    auto_enroll: { enabled: false, attestation_version: 'v1',
      attestation_text: 'Everyone enrolled at these cameras signed a written release.', daily_cap: 50,
      paused_until: null },
    last_erasure_at: null,
    pending_requests: [],
    ...overrides,
  }
}

function changeRequest(overrides: Record<string, unknown> = {}) {
  return {
    id: 40, action: 'faces.camera.audience',
    description: 'Reclassify who a camera sees (consented population or employees only)',
    params: { camera_id: 1, audience: 'consented_population' }, status: 'pending', requested_by: 1,
    required_approvals: 2, approved_by: [1], created_at: new Date().toISOString(), expires_at: FUTURE,
    approved_at: null, execute_after: null, resolved_at: null, result: null, failure_reason: null,
    ...overrides,
  }
}

function release(overrides: Record<string, unknown> = {}) {
  return {
    id: 5, signer_name: 'Dana Reyes', signed_at: '2026-12-01T00:00:00Z', term_end: FUTURE,
    release_doc_sha256: 'c'.repeat(64), covers_auto_enrollment: true, covers_suppression: false,
    is_minor: false, parental_release: false, revoked_at: null, ...overrides,
  }
}

const provisional = {
  id: 11, name: 'Person 11', label: null, provisional: true, status: 'auto-enrolled · unverified',
  release_id: null, source: 'auto', first_enrolled_at: '2026-12-13T00:00:00Z', last_seen_at: null,
  sighting_count: 2, expires_at: new Date(Date.now() + 3 * 86_400_000).toISOString(), has_thumbnail: false,
}

const linked = {
  ...provisional, id: 12, name: 'Sam Lee', provisional: false, status: 'linked to a signed release',
  release_id: 6, expires_at: FUTURE,
}

function managerHandlers(opts: {
  role?: string
  onboarding?: () => Record<string, unknown>
  releases?: unknown[]
  identities?: unknown[]
  ownerCount?: number
} = {}) {
  return [
    me(opts.role ?? 'owner'),
    http.get('/api/faces/onboarding', () => HttpResponse.json(opts.onboarding ? opts.onboarding() : onboarding())),
    http.get('/api/faces/releases', () => HttpResponse.json(opts.releases ?? [])),
    http.get('/api/faces/identities', () => HttpResponse.json(opts.identities ?? [])),
    http.get('/api/footage/changes', () =>
      HttpResponse.json({ can_approve: true, current_user_id: 1, owner_count: opts.ownerCount ?? 1,
        approvals_required: 1, requests: [] }),
    ),
  ]
}

function renderPage() {
  return render(
    <MemoryRouter>
      <ToastProvider>
        <People />
      </ToastProvider>
    </MemoryRouter>,
  )
}

describe('People page', () => {
  it('lets an owner acknowledge the biometric policy with its hash', async () => {
    let acknowledged = false
    let body: unknown = null
    server.use(
      ...managerHandlers({
        onboarding: () => onboarding({
          onboarding_state: acknowledged ? 'active' : 'not_started',
          policy: { version: '2026-12', text: 'Sentinel biometric policy.', hash: POLICY_HASH,
            acknowledged, acknowledged_at: acknowledged ? '2026-12-14T00:00:00Z' : null },
        }),
      }),
      http.post('/api/faces/onboarding/acknowledge', async ({ request }) => {
        body = await request.json()
        acknowledged = true
        return HttpResponse.json({ onboarding_state: 'active' })
      }),
    )
    const user = userEvent.setup()
    renderPage()
    expect(await screen.findByTestId('policy-text')).toHaveTextContent('Sentinel biometric policy.')
    await user.click(screen.getByRole('button', { name: 'I acknowledge' }))
    await waitFor(() => expect(body).toEqual({ policy_hash: POLICY_HASH }))
    expect(await screen.findByText(/Acknowledged .*version 2026-12/)).toBeInTheDocument()
  })

  it('shows a widening camera change as awaiting approval', async () => {
    let requested = false
    let patchBody: unknown = null
    server.use(
      ...managerHandlers({
        onboarding: () => onboarding({ pending_requests: requested ? [changeRequest()] : [] }),
      }),
      http.patch('/api/faces/cameras/1', async ({ request }) => {
        patchBody = await request.json()
        requested = true
        return HttpResponse.json({ camera_id: 1, audience: 'public_facing', face_recognition_enabled: false,
          pending_requests: [changeRequest()] })
      }),
    )
    const user = userEvent.setup()
    renderPage()
    const select = await screen.findByLabelText('Audience for Front door')
    await user.selectOptions(select, 'consented_population')
    await waitFor(() => expect(patchBody).toEqual({ audience: 'consented_population' }))
    const row = screen.getByTestId('face-camera-1')
    expect(await within(row).findByText('Awaiting approval')).toBeInTheDocument()
    expect(within(row).getByText(/An admin can approve/)).toBeInTheDocument()
    // The single owner who asked cannot approve their own request before 24 hours.
    const pendingCard = screen.getByTestId('face-change-request')
    expect(within(pendingCard).queryByRole('button', { name: /approve|re-confirm/i })).not.toBeInTheDocument()
    expect(within(pendingCard).getByText(/re-confirm after/)).toBeInTheDocument()
  })

  it('lets a single owner re-confirm after 24 hours and admins approve face requests only', async () => {
    const old = new Date(Date.now() - 25 * 3_600_000).toISOString()
    server.use(...managerHandlers({
      onboarding: () => onboarding({ pending_requests: [changeRequest({ created_at: old })] }),
    }))
    renderPage()
    const card = await screen.findByTestId('face-change-request')
    expect(within(card).getByRole('button', { name: 'Re-confirm' })).toBeInTheDocument()
  })

  it('hides Approve from admins for non-face requests', async () => {
    server.use(
      me('admin', 2),
      ...managerHandlers({
        role: 'admin',
        onboarding: () => onboarding({ pending_requests: [changeRequest({ action: 'tenant.wipe_footage',
          description: 'Delete all tenant footage and data', params: {} })] }),
      }),
    )
    renderPage()
    const card = await screen.findByTestId('face-change-request')
    expect(within(card).queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument()
    expect(within(card).getByText('Only owners can approve this change.')).toBeInTheDocument()
  })

  it('shows Approve to an admin for a face request', async () => {
    server.use(
      me('admin', 2),
      ...managerHandlers({ role: 'admin', onboarding: () => onboarding({ pending_requests: [changeRequest()] }) }),
    )
    renderPage()
    const card = await screen.findByTestId('face-change-request')
    expect(within(card).getByRole('button', { name: 'Approve' })).toBeInTheDocument()
    expect(within(card).queryByRole('button', { name: 'Reject' })).not.toBeInTheDocument()
  })

  it('requires the attestation checkbox before requesting automatic enrollment', async () => {
    let body: unknown = null
    server.use(
      ...managerHandlers(),
      http.post('/api/faces/auto-enroll', async ({ request }) => {
        body = await request.json()
        return HttpResponse.json(
          { status: 'pending_approval', detail: 'Awaiting approval', change_request: changeRequest({
            action: 'faces.auto_enroll.enable', params: { daily_cap: 50 } }) },
          { status: 202 },
        )
      }),
    )
    const user = userEvent.setup()
    renderPage()
    expect(await screen.findByTestId('attestation-text'))
      .toHaveTextContent('Everyone enrolled at these cameras signed a written release.')
    const submit = screen.getByRole('button', { name: 'Request automatic enrollment' })
    expect(submit).toBeDisabled()
    await user.click(screen.getByLabelText(/I attest that the statement above is true/))
    expect(submit).toBeEnabled()
    await user.click(submit)
    await waitFor(() => expect(body).toEqual({ attested: true, attestation_version: 'v1', daily_cap: 50 }))
  })

  it('computes the release SHA-256 in the browser and never uploads the file', async () => {
    let body: Record<string, unknown> | null = null
    let contentType: string | null = null
    server.use(
      ...managerHandlers(),
      http.post('/api/faces/releases', async ({ request }) => {
        contentType = request.headers.get('content-type')
        body = await request.json() as Record<string, unknown>
        return HttpResponse.json(release(), { status: 201 })
      }),
    )
    const content = 'signed release document contents'
    const expected = await hexDigest(content)
    const user = userEvent.setup()
    renderPage()
    await user.type(await screen.findByLabelText('Signer name'), 'Dana Reyes')
    fireEvent.change(screen.getByLabelText('Signed on'), { target: { value: '2026-12-01' } })
    fireEvent.change(screen.getByLabelText('Release ends on'), { target: { value: '2027-12-01' } })
    expect(screen.getByText(/The file is not uploaded/)).toBeInTheDocument()
    await user.upload(screen.getByLabelText('Signed release document'), new File([content], 'release.pdf',
      { type: 'application/pdf' }))
    expect(await screen.findByTestId('release-hash')).toHaveTextContent(expected)
    await user.click(screen.getByRole('button', { name: 'Add release' }))
    await waitFor(() => expect(body).not.toBeNull())
    expect(contentType).toContain('application/json')
    expect(Object.keys(body!).sort()).toEqual([
      'covers_auto_enrollment', 'covers_suppression', 'is_minor', 'parental_release', 'release_doc_sha256',
      'signed_at', 'signer_name', 'term_end',
    ])
    expect(body!.release_doc_sha256).toBe(expected)
    expect(JSON.stringify(body)).not.toContain(content)
  })

  it('shows provisional identities neutrally, blocks renaming them and links them to a release', async () => {
    let linkBody: unknown = null
    server.use(
      ...managerHandlers({ releases: [release()], identities: [provisional, linked] }),
      http.post('/api/faces/identities/11/link', async ({ request }) => {
        linkBody = await request.json()
        return HttpResponse.json({ ...provisional, provisional: false, name: 'Dana Reyes' })
      }),
    )
    const user = userEvent.setup()
    renderPage()
    const cards = await screen.findAllByTestId('identity-card')
    const first = cards[0]
    expect(within(first).getByText('auto-enrolled · unverified')).toBeInTheDocument()
    expect(within(first).getByRole('img', { name: /Face thumbnail for Person 11/ })).toBeInTheDocument()
    expect(within(first).getByText(/Expires in 2 days|Expires in 3 days/)).toBeInTheDocument()
    expect(within(first).getByRole('button', { name: 'Rename Person 11' })).toBeDisabled()
    expect(within(first).getByText(/Link this identity to a signed release before naming it/)).toBeInTheDocument()
    expect(within(cards[1]).getByRole('button', { name: 'Rename Sam Lee' })).toBeEnabled()

    await user.click(within(first).getByRole('button', { name: 'Link Person 11 to a release' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByLabelText('Name to show')).toHaveValue('Dana Reyes')
    await user.click(within(dialog).getByRole('button', { name: 'Link identity' }))
    await waitFor(() => expect(linkBody).toEqual({ release_id: 5, name: 'Dana Reyes' }))
  })

  it('offers only releases that cover suppression when erasing with a do-not-re-enroll template', async () => {
    let erasedUrl: string | null = null
    server.use(
      ...managerHandlers({
        releases: [release(), release({ id: 6, signer_name: 'Sam Lee', covers_suppression: true })],
        identities: [linked],
      }),
      http.delete('/api/faces/identities/12', ({ request }) => {
        erasedUrl = request.url
        return new HttpResponse(null, { status: 204 })
      }),
    )
    const user = userEvent.setup()
    renderPage()
    await user.click(await screen.findByRole('button', { name: 'Erase Sam Lee' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/nameless, encrypted face template/)).toBeInTheDocument()
    await user.click(within(dialog).getByLabelText('Keep a do-not-re-enroll template'))
    const select = within(dialog).getByLabelText('Release that covers it')
    const options = within(select).getAllByRole('option').map((o) => o.textContent)
    expect(options).toEqual(['Sam Lee'])
    await user.click(within(dialog).getByRole('button', { name: 'Erase identity' }))
    await waitFor(() => expect(erasedUrl).toContain('suppress_release_id=6'))
  })

  it('closes dialogs with Escape', async () => {
    server.use(...managerHandlers({ identities: [linked] }))
    const user = userEvent.setup()
    renderPage()
    await user.click(await screen.findByRole('button', { name: 'Erase Sam Lee' }))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('shows sightings to owners only', async () => {
    let sightingsRequests = 0
    server.use(
      ...managerHandlers({ identities: [linked] }),
      http.get('/api/faces/sightings', () => {
        sightingsRequests += 1
        return HttpResponse.json([
          { id: 90, identity_id: 12, camera_id: 1, seen_at: '2026-12-14T10:00:00Z', band: 'strong',
            provisional: false, has_thumbnail: false },
        ])
      }),
    )
    renderPage()
    const row = await screen.findByTestId('sighting-row')
    expect(within(row).getByText('Sam Lee')).toBeInTheDocument()
    expect(within(row).getByText(/Front door · Strong match/)).toBeInTheDocument()
    expect(within(row).getByRole('img', { name: /Face thumbnail for Sam Lee/ })).toBeInTheDocument()
    expect(sightingsRequests).toBeGreaterThan(0)
  })

  it('hides sightings from admins', async () => {
    let sightingsRequests = 0
    server.use(
      ...managerHandlers({ role: 'admin', identities: [linked] }),
      http.get('/api/faces/sightings', () => {
        sightingsRequests += 1
        return HttpResponse.json([])
      }),
    )
    renderPage()
    expect(await screen.findByTestId('sightings-owner-only')).toHaveTextContent(/owners only/)
    expect(screen.queryByTestId('sighting-row')).not.toBeInTheDocument()
    expect(screen.queryByText('Sightings, newest first')).not.toBeInTheDocument()
    expect(sightingsRequests).toBe(0)
  })

  it('shows viewers status only', async () => {
    let managerRequests = 0
    const count = () => {
      managerRequests += 1
      return HttpResponse.json({ detail: 'Owner or admin access required' }, { status: 403 })
    }
    server.use(
      me('viewer', 3),
      http.get('/api/faces/onboarding', count),
      http.get('/api/faces/identities', count),
      http.get('/api/faces/releases', count),
      http.get('/api/faces/sightings', count),
    )
    renderPage()
    expect(await screen.findByText('Face recognition is ready')).toBeInTheDocument()
    expect(await screen.findByTestId('viewer-note')).toHaveTextContent('Ask an owner or admin')
    expect(screen.queryByText('Identities')).not.toBeInTheDocument()
    expect(screen.queryByText('Release roster')).not.toBeInTheDocument()
    expect(managerRequests).toBe(0)
  })

  it('warns that a recently erased person may reappear', async () => {
    server.use(...managerHandlers({
      onboarding: () => onboarding({ last_erasure_at: new Date(Date.now() - 2 * 86_400_000).toISOString() }),
    }))
    renderPage()
    expect(await screen.findByTestId('recent-erasure')).toHaveTextContent(
      'A recently erased person may reappear as a new provisional identity if seen again. Revoke their roster entry and site access.',
    )
  })

  it('never shows percentages or words that imply reading people', async () => {
    server.use(
      ...managerHandlers({
        releases: [release(), release({ id: 6, signer_name: 'Sam Lee', covers_suppression: true })],
        identities: [provisional, linked],
        onboarding: () => onboarding({
          pending_requests: [changeRequest()],
          auto_enroll: { enabled: true, attestation_version: 'v1', attestation_text: 'Attested.', daily_cap: 50,
            paused_until: FUTURE },
          last_erasure_at: new Date().toISOString(),
        }),
      }),
      http.get('/api/faces/status', () => HttpResponse.json({
        enabled: false, models_ready: false, service: 'not_reporting', ready: false, embedding_model: 'arcface-r100',
        embedding_dim: 512, thresholds: { recognized: 0.42, watchlist: 0.5, source: 'unmeasured',
          note: 'Similarity is not a probability.' }, onboarding_state: 'not_started', auto_enroll: true,
      })),
      http.get('/api/faces/sightings', () => HttpResponse.json([
        { id: 90, identity_id: 12, camera_id: 1, seen_at: '2026-12-14T10:00:00Z', band: 'possible',
          provisional: false, has_thumbnail: false },
      ])),
    )
    renderPage()
    await screen.findByTestId('sighting-row')
    await screen.findAllByTestId('identity-card')
    expect(screen.getByText(/Face recognition is for site security only/)).toBeInTheDocument()
    expect(screen.getAllByText(/not a probability/).length).toBeGreaterThan(0)
    expect(screen.getByText(/Paused until/)).toBeInTheDocument()
    const text = document.body.textContent ?? ''
    expect(text).not.toContain('%')
    expect(text).not.toMatch(/thinking|intent|mind/i)
  })
})
