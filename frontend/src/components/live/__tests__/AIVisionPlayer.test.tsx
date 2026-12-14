import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import axe from 'axe-core'
import AIVisionPlayer from '../AIVisionPlayer'
import LiveHUD from '../LiveHUD'
import IdentityCard from '../IdentityCard'
import { FakeSocket, frame } from '../../../test/fakeSocket'
import type { Zone } from '@/lib/api'

const TOGGLES = { boxes: true, trails: true, faces: true, zones: true, hud: true }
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
