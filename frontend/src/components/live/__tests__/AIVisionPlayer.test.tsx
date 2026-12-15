import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import axe from 'axe-core'
import AIVisionPlayer from '../AIVisionPlayer'
import LiveHUD from '../LiveHUD'
import IdentityCard from '../IdentityCard'
import InferenceTracePanel from '../../InferenceTracePanel'
import { FakeSocket, frame } from '../../../test/fakeSocket'
import { server } from '../../../test/mocks/server'
import type { Zone } from '@/lib/api'

const TOGGLES = { boxes: true, trails: true, faces: true, patterns: true, zones: true, hud: true }
const ZONES: Zone[] = [{ id: 2, profile_id: 1, camera_id: 4, name: 'Lobby', zone_type: 'restricted', polygon: [[0, 0], [0.5, 0], [0.5, 1], [0, 1]], config: null, is_enabled: true }]

async function axeViolations(container: HTMLElement) {
  const results = await axe.run(container, { rules: { 'color-contrast': { enabled: false } } })
  return results.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`)
}

function renderPlayer(extra: Partial<React.ComponentProps<typeof AIVisionPlayer>> = {}) {
  const decode = vi.fn(async () => ({ width: 1280, height: 720, close: vi.fn() }) as unknown as ImageBitmap)
  const utils = render(
    <MemoryRouter>
      <AIVisionPlayer
        cameraId={4}
        cameraName="Front door"
        zones={ZONES}
        mode="guard"
        allowedModes={['guard', 'analyst', 'cinematic']}
        toggles={TOGGLES}
        onToggle={vi.fn()}
        reducedMotion={false}
        getTicket={async () => 'ticket-xyz'}
        createSocket={(url) => new FakeSocket(url) as unknown as WebSocket}
        decode={decode}
        {...extra}
      />
    </MemoryRouter>,
  )
  return { ...utils, decode }
}

async function liveSocket() {
  await waitFor(() => expect(FakeSocket.instances.length).toBeGreaterThan(0))
  const socket = FakeSocket.instances[0]
  socket.open()
  socket.message({ t: 'hello', cam: 4, role: 'owner', mode: 'guard', modes: ['guard', 'analyst', 'cinematic'], names: false, expires_in: 900, max_fps: 15 })
  return socket
}

function perception(seq: number, ts: number) {
  return { t: 'p', seq, ts, w: 1280, h: 720, ms: 6.4, fps: 10, objs: [{ id: 3, c: 'person', p: 0.9, b: [10, 10, 200, 400], age: 3, v: [0, 0] }], zones: [{ id: 2, hit: [3] }], focus: [3] }
}

describe('AIVisionPlayer', () => {
  beforeEach(() => {
    FakeSocket.instances = []
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  })
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('connects with a live ticket and shows the HUD from real packets', async () => {
    const onStatusChange = vi.fn()
    renderPlayer({ onStatusChange })
    const socket = await liveSocket()
    expect(socket.url).toContain('/ws/live/4?ticket=ticket-xyz')
    expect(onStatusChange).toHaveBeenCalledWith('live')
    const now = Date.now() / 1000
    socket.message(frame(1, now))
    socket.message(perception(1, now))
    const hud = await screen.findByRole('group', { name: 'AI Vision status' })
    await waitFor(() => expect(within(hud).getByText(/AI 10\.0 fps/)).toBeInTheDocument(), { timeout: 2000 })
    expect(within(hud).getByText(/GPU ms 6\.4/)).toBeInTheDocument()
    expect(screen.getByRole('img', { name: 'Front door live view with AI overlay' })).toBeInTheDocument()
    expect(JSON.parse(socket.sent[0])).toEqual({ t: 'mode', mode: 'guard' })
  })

  it('shows "AI PAUSED – video only" when perception stops but video continues', async () => {
    renderPlayer()
    const socket = await liveSocket()
    const now = Date.now() / 1000
    socket.message(frame(1, now))
    socket.message(perception(1, now))
    for (let i = 2; i < 30; i += 1) {
      await new Promise((resolve) => setTimeout(resolve, 60))
      socket.message(frame(i, now + i / 15))
    }
    expect(await screen.findByText('AI PAUSED – video only', {}, { timeout: 2500 })).toBeInTheDocument()
  })

  it('pins alert banners with a link to the alerts page', async () => {
    renderPlayer()
    const socket = await liveSocket()
    socket.message({ t: 'e', kind: 'alert', seq: 1, ts: Date.now() / 1000, id: 3, sev: 'critical', type: 'intrusion', text: 'ALERT · Intrusion · Lobby', event: 'e1', flood: false })
    const banner = await screen.findByRole('alert', {}, { timeout: 2000 })
    expect(banner).toHaveTextContent('ALERT · Intrusion · Lobby')
    expect(within(banner).getByRole('link', { name: 'Open alerts' })).toHaveAttribute('href', '/alerts?camera_id=4')
  })

  it('reports viewer limits to the operator', async () => {
    renderPlayer()
    await waitFor(() => expect(FakeSocket.instances.length).toBe(1))
    FakeSocket.instances[0].serverClose(4429)
    expect(await screen.findByText(/Viewer limit reached/)).toBeInTheDocument()
  })

  it('has no accessibility violations', async () => {
    const { container } = renderPlayer()
    await liveSocket()
    await screen.findByRole('group', { name: 'AI Vision status' })
    expect(await axeViolations(container)).toEqual([])
  })

  it('shows the Event score (uncalibrated) meter ONLY when pt.risk is present and never persists keypoints to browser storage', async () => {
    localStorage.clear()
    sessionStorage.clear()
    const { container } = renderPlayer()
    const socket = await liveSocket()
    const now = Date.now() / 1000
    const distinctiveKeypoints: Array<[number, number, number]> = Array.from({ length: 17 }, (_, idx) => [
      713 + idx,
      419 + idx,
      8,
    ])

    // 1. Packet with skeletons + inactive pattern, NO risk (gate closed or below threshold): meter must NOT render
    socket.message(frame(1, now))
    socket.message({
      ...perception(1, now),
      pt: {
        sk: [{ b: [10, 10, 200, 400], k: distinctiveKeypoints }],
        inactive: ['contact_impulse'],
      },
    })

    await waitFor(
      () =>
        expect(screen.getByTestId('live-pattern-inactive')).toHaveTextContent(
          'Contact impulse (push or strike): Inactive (insufficient frame rate)',
        ),
      { timeout: 2500 },
    )
    expect(screen.queryByRole('meter')).toBeNull()

    // 2. Packet with pt.risk present (gate open & >= early-warning threshold) + welfare stage + shadow indicator
    socket.message(frame(2, now + 0.08))
    socket.message({
      ...perception(2, now + 0.08),
      pt: {
        sk: [{ b: [10, 10, 200, 400], k: distinctiveKeypoints }],
        inactive: ['contact_impulse'],
        risk: 0.78,
        stage: 'welfare',
        groups: [{ b: [10, 10, 200, 400], pattern: 'person_down', level: 'high' }],
        sh: true,
      },
    })

    const meter = await screen.findByRole('meter', { name: 'Event score (uncalibrated)' }, { timeout: 2500 })
    expect(meter).toHaveAttribute('aria-valuemin', '0')
    expect(meter).toHaveAttribute('aria-valuemax', '1')
    expect(meter).toHaveAttribute('aria-valuenow', '0.78')
    expect(meter.getAttribute('aria-valuetext')).not.toContain('%')
    expect(meter).toHaveAttribute('tabindex', '0')
    expect(screen.getByText('Welfare check').closest('[data-stage="welfare"]')).toBeInTheDocument()
    expect(screen.getByTestId('live-pattern-shadow')).toHaveTextContent('Shadow pilot (no live alerts)')
    expect(await axeViolations(container)).toEqual([])

    // 3. Privacy invariant: zero keypoints or `pt.sk` entries written to localStorage or sessionStorage
    const dumpStorage = (store: Storage) =>
      Array.from({ length: store.length }, (_, i) => {
        const key = store.key(i) ?? ''
        return `${key}=${store.getItem(key) ?? ''}`
      }).join('\n')
    const persisted = `${dumpStorage(localStorage)}\n${dumpStorage(sessionStorage)}`
    expect(persisted).not.toContain('713')
    expect(persisted).not.toContain('419')
    expect(persisted).not.toContain('"sk"')
  })
})

describe('InferenceTracePanel pattern stage', () => {
  it('renders and filters stage "pattern" entries without track linkage', async () => {
    server.use(
      http.get('/api/inference/trace/:cameraId', () =>
        HttpResponse.json({
          camera_id: 4,
          cursor: 'c2',
          inference: { state: 'running', device: 'CUDA' },
          models: [
            { stage: 'detect', name: 'yolov8s', available: true },
            { stage: 'pattern', name: 'rtmpose-t-body7', available: true },
          ],
          entries: [
            {
              id: '1',
              ts: '2026-12-15T12:00:00.100Z',
              stage: 'pattern',
              message: 'Person down — welfare check: event score 0.76 >= 0.70 (uncalibrated)',
              data: { pattern: 'person_down', stage: 'welfare', track: 99 },
            },
          ],
        }),
      ),
    )

    render(<InferenceTracePanel cameraId={4} />)
    expect(await screen.findByText(/Person down — welfare check: event score 0\.76/)).toBeInTheDocument()
    expect(screen.queryByRole('img', { name: 'track 99' })).toBeNull()

    const patternFilterBtn = screen.getByRole('button', { name: 'pattern' })
    expect(patternFilterBtn).toHaveAttribute('aria-pressed', 'true')
    fireEvent.click(patternFilterBtn)
    expect(patternFilterBtn).toHaveAttribute('aria-pressed', 'false')
    expect(screen.queryByText(/Person down — welfare check: event score 0\.76/)).toBeNull()
  })
})

describe('LiveHUD modes', () => {
  const stats = { videoFps: 15, rxFps: 15, aiFps: 10, gpuMs: 6, gpuHistory: [5, 6, 7], tracked: 4, jitterMs: 80, facesKnown: 2, facesNew: 1 }

  it('limits Analyst mode to owners and admins', () => {
    const onModeChange = vi.fn()
    render(<LiveHUD stats={stats} mode="guard" allowedModes={['guard', 'cinematic']} onModeChange={onModeChange} toggles={TOGGLES} onToggle={vi.fn()} reducedMotion={false} live stale={false} />)
    const analyst = screen.getByRole('radio', { name: 'Analyst' })
    expect(analyst).toBeDisabled()
    expect(analyst).toHaveAttribute('title', 'Analyst mode is available to owners and administrators')
    expect(screen.getByRole('radio', { name: 'Guard' })).toHaveAttribute('aria-checked', 'true')
    screen.getByRole('radio', { name: 'Cinematic' }).click()
    expect(onModeChange).toHaveBeenCalledWith('cinematic')
  })

  it('reduced motion forces Guard and stops the heartbeat animation', () => {
    render(<LiveHUD stats={stats} mode="analyst" allowedModes={['guard', 'analyst', 'cinematic']} onModeChange={vi.fn()} toggles={TOGGLES} onToggle={vi.fn()} reducedMotion live stale={false} />)
    expect(screen.getByRole('radio', { name: 'Guard' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByRole('radio', { name: 'Analyst' })).toBeDisabled()
    const beat = screen.getByRole('img', { name: /AI heartbeat/ })
    expect(beat.className).not.toContain('live-heartbeat')
  })

  it('blinks the heartbeat at the real AI fps', () => {
    render(<LiveHUD stats={stats} mode="guard" allowedModes={['guard']} onModeChange={vi.fn()} toggles={TOGGLES} onToggle={vi.fn()} reducedMotion={false} live stale={false} />)
    const beat = screen.getByRole('img', { name: /AI heartbeat/ })
    expect(beat.className).toContain('live-heartbeat')
    expect(beat.style.animationDuration).toBe('0.1s')
  })

  it('Cinematic hides counts; Analyst shows faces known/new today', () => {
    const { rerender } = render(<LiveHUD stats={stats} mode="cinematic" allowedModes={['guard', 'analyst', 'cinematic']} onModeChange={vi.fn()} toggles={TOGGLES} onToggle={vi.fn()} reducedMotion={false} live stale={false} />)
    expect(screen.queryByText(/tracked/)).toBeNull()
    expect(screen.queryByText(/known today/)).toBeNull()
    rerender(<LiveHUD stats={stats} mode="analyst" allowedModes={['guard', 'analyst', 'cinematic']} onModeChange={vi.fn()} toggles={TOGGLES} onToggle={vi.fn()} reducedMotion={false} live stale={false} />)
    expect(screen.getByText('4 tracked')).toBeInTheDocument()
    expect(screen.getByText(/2 known today · 1 new today/)).toBeInTheDocument()
  })

  it('HUD and identity card have no accessibility violations', async () => {
    const { container } = render(
      <div>
        <LiveHUD stats={stats} mode="guard" allowedModes={['guard', 'analyst', 'cinematic']} onModeChange={vi.fn()} toggles={TOGGLES} onToggle={vi.fn()} reducedMotion={false} live stale={false} />
        <ul>
          <IdentityCard
            track={{ id: 3, cls: 'person', dwell: 14, zones: ['Lobby'], identity: 'Known', identityNote: 'strong match · 2/3 agree · auto-enrolled · unverified', predicted: false }}
            highlighted={false}
            showId
            onHover={vi.fn()}
          />
        </ul>
      </div>,
    )
    expect(await axeViolations(container)).toEqual([])
  })
})
