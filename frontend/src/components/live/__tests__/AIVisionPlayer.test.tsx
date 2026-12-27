import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import axe from 'axe-core'
import AIVisionPlayer from '../AIVisionPlayer'
import LiveHUD from '../LiveHUD'
import IdentityCard from '../IdentityCard'
import InferenceTracePanel from '../../InferenceTracePanel'
import { resetStreamConfigCache, useStreamConfig } from '@/hooks/useStreamConfig'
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
  act(() => {
    socket.open()
    socket.message({ t: 'hello', cam: 4, role: 'owner', mode: 'guard', modes: ['guard', 'analyst', 'cinematic'], names: false, expires_in: 900, max_fps: 15 })
  })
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
    act(() => {
      socket.message(frame(1, now))
      socket.message(perception(1, now))
    })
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
    act(() => {
      socket.message(frame(1, now))
      socket.message(perception(1, now))
    })
    for (let i = 2; i < 30; i += 1) {
      await new Promise((resolve) => setTimeout(resolve, 60))
      act(() => {
        socket.message(frame(i, now + i / 15))
      })
    }
    expect(await screen.findByText('AI PAUSED – video only', {}, { timeout: 2500 })).toBeInTheDocument()
  })

  it('pins alert banners with a link to the alerts page', async () => {
    renderPlayer()
    const socket = await liveSocket()
    act(() => {
      socket.message({ t: 'e', kind: 'alert', seq: 1, ts: Date.now() / 1000, id: 3, sev: 'critical', type: 'intrusion', text: 'ALERT · Intrusion · Lobby', event: 'e1', flood: false })
    })
    const banner = await screen.findByRole('alert', {}, { timeout: 2000 })
    expect(banner).toHaveTextContent('ALERT · Intrusion · Lobby')
    expect(within(banner).getByRole('link', { name: 'Open alerts' })).toHaveAttribute('href', '/alerts?camera_id=4')
  })

  it('reports viewer limits to the operator', async () => {
    renderPlayer()
    await waitFor(() => expect(FakeSocket.instances.length).toBe(1))
    act(() => {
      FakeSocket.instances[0].serverClose(4429)
    })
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
    act(() => {
      socket.message(frame(1, now))
      socket.message({
        ...perception(1, now),
        pt: {
          sk: [{ b: [10, 10, 200, 400], k: distinctiveKeypoints }],
          inactive: ['contact_impulse'],
        },
      })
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
    act(() => {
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
    act(() => {
      screen.getByRole('radio', { name: 'Cinematic' }).click()
    })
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

class MockRTCPeerConnection {
  static instances: MockRTCPeerConnection[] = []
  readonly config: RTCConfiguration | undefined
  iceGatheringState: RTCIceGatheringState = 'new'
  iceConnectionState: RTCIceConnectionState = 'new'
  connectionState: RTCPeerConnectionState = 'new'
  localDescription: RTCSessionDescriptionInit | null = null
  remoteDescription: RTCSessionDescriptionInit | null = null
  closed = false
  transceivers: Array<{ kind: string; init?: RTCRtpTransceiverInit }> = []
  ontrack: ((event: RTCTrackEvent) => void) | null = null
  onicecandidate: ((event: RTCPeerConnectionIceEvent) => void) | null = null
  onicegatheringstatechange: (() => void) | null = null
  oniceconnectionstatechange: (() => void) | null = null
  onconnectionstatechange: (() => void) | null = null

  constructor(config?: RTCConfiguration) {
    this.config = config
    MockRTCPeerConnection.instances.push(this)
  }

  addTransceiver(kind: string, init?: RTCRtpTransceiverInit) {
    this.transceivers.push({ kind, init })
    return {} as RTCRtpTransceiver
  }

  async createOffer(): Promise<RTCSessionDescriptionInit> {
    return {
      type: 'offer',
      sdp: 'v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\na=ice-ufrag:ufrag123\r\na=ice-pwd:pwd4567890123456789012\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=mid:0\r\n',
    }
  }

  async setLocalDescription(desc: RTCSessionDescriptionInit): Promise<void> {
    this.localDescription = desc
    this.iceGatheringState = 'complete'
    this.onicegatheringstatechange?.()
  }

  async setRemoteDescription(desc: RTCSessionDescriptionInit): Promise<void> {
    this.remoteDescription = desc
  }

  emitTrack() {
    const fakeStream = { id: 'whep-stream-4' } as unknown as MediaStream
    this.ontrack?.({
      streams: [fakeStream],
      track: { kind: 'video' } as MediaStreamTrack,
    } as unknown as RTCTrackEvent)
  }

  emitCandidate(candidate: string, sdpMid = '0') {
    this.onicecandidate?.({
      candidate: { candidate, sdpMid } as RTCIceCandidate,
    } as unknown as RTCPeerConnectionIceEvent)
  }

  setIceConnectionState(next: RTCIceConnectionState) {
    this.iceConnectionState = next
    this.oniceconnectionstatechange?.()
  }

  close() {
    this.closed = true
  }
}

function StreamConfigWiredPlayer({
  getTicket,
  decode,
  whepTimeoutMs,
}: {
  getTicket?: (cameraId: number, purpose?: 'live' | 'whep') => Promise<string>
  decode?: (blob: Blob) => Promise<ImageBitmap>
  whepTimeoutMs?: number
}) {
  const streamConfig = useStreamConfig()
  return (
    <AIVisionPlayer
      cameraId={4}
      cameraName="Front door"
      zones={ZONES}
      mode="guard"
      allowedModes={['guard', 'analyst', 'cinematic']}
      toggles={TOGGLES}
      onToggle={vi.fn()}
      reducedMotion={false}
      getTicket={getTicket ?? (async (_id, purpose) => `ticket-${purpose ?? 'live'}`)}
      createSocket={(url) => new FakeSocket(url) as unknown as WebSocket}
      decode={decode ?? vi.fn(async () => ({ width: 1280, height: 720, close: vi.fn() }) as unknown as ImageBitmap)}
      whepEnabled={streamConfig.whep_enabled}
      whepIceServers={streamConfig.whep_ice_servers}
      whepPath={streamConfig.whep_path}
      whepTimeoutMs={whepTimeoutMs}
    />
  )
}

function setVideoMetrics(video: HTMLVideoElement, width: number, height: number, readyState: number) {
  Object.defineProperty(video, 'videoWidth', { value: width, configurable: true })
  Object.defineProperty(video, 'videoHeight', { value: height, configurable: true })
  Object.defineProperty(video, 'readyState', { value: readyState, configurable: true })
}

describe('AIVisionPlayer WHEP transport, first-frame gate, trickle ICE & fallback', () => {
  const originalRtc = globalThis.RTCPeerConnection
  const originalPlay = HTMLMediaElement.prototype.play

  beforeEach(() => {
    FakeSocket.instances = []
    MockRTCPeerConnection.instances = []
    resetStreamConfigCache()
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
    globalThis.RTCPeerConnection = MockRTCPeerConnection as unknown as typeof RTCPeerConnection
    HTMLMediaElement.prototype.play = vi.fn().mockResolvedValue(undefined)
  })

  afterEach(() => {
    globalThis.RTCPeerConnection = originalRtc
    HTMLMediaElement.prototype.play = originalPlay
    resetStreamConfigCache()
    vi.restoreAllMocks()
  })

  it('loads /api/stream/config via useStreamConfig and passes whepEnabled + iceServers to RTCPeerConnection', async () => {
    const whepPosts: string[] = []
    server.use(
      http.get('/api/stream/config', () =>
        HttpResponse.json({
          live_transport: 'whep_with_ws_fallback',
          live_path: '/ws/live/{camera_id}',
          whep_enabled: true,
          whep_path: '/whep/cam_{camera_id}',
          whep_ice_servers: ['stun:stun.example.com:3478', 'turn:turn.example.com:3478'],
          max_viewers_per_camera: 4,
          max_sockets_per_user: 6,
          max_fps: 15,
          session_max_hours: 12,
        }),
      ),
      http.post('/whep/cam_4/whep', ({ request }) => {
        whepPosts.push(request.url)
        return new HttpResponse('v=0\r\ns=answer\r\n', {
          status: 201,
          headers: {
            'Content-Type': 'application/sdp',
            Location: '/whep/cam_4/whep/sess-config',
          },
        })
      }),
      http.delete('/whep/cam_4/whep/sess-config', () => new HttpResponse(null, { status: 200 })),
    )

    render(
      <MemoryRouter>
        <StreamConfigWiredPlayer />
      </MemoryRouter>,
    )

    await waitFor(() => expect(MockRTCPeerConnection.instances.length).toBe(1))
    const pc = MockRTCPeerConnection.instances[0]
    expect(pc.config).toEqual({
      iceServers: [
        { urls: 'stun:stun.example.com:3478' },
        { urls: 'turn:turn.example.com:3478' },
      ],
    })
    await waitFor(() => expect(whepPosts.length).toBe(1))
    expect(whepPosts[0]).toContain('/whep/cam_4/whep?ticket=ticket-whep')
  })

  it('gracefully falls back to WebSocket-only defaults when /api/stream/config fails', async () => {
    server.use(
      http.get('/api/stream/config', () => HttpResponse.error()),
    )

    render(
      <MemoryRouter>
        <StreamConfigWiredPlayer />
      </MemoryRouter>,
    )

    const socket = await liveSocket()
    expect(socket.url).toContain('/ws/live/4?ticket=ticket-live')
    await new Promise((resolve) => setTimeout(resolve, 60))
    expect(MockRTCPeerConnection.instances.length).toBe(0)
    expect(screen.queryByTestId('live-transport-badge')).toBeNull()
  })

  it('gates WebRTC handoff on first decoded frame (keeping WS JPEG active until videoWidth > 0 && readyState >= 2)', async () => {
    server.use(
      http.post('/whep/cam_4/whep', () =>
        new HttpResponse('v=0\r\ns=answer\r\n', {
          status: 201,
          headers: {
            'Content-Type': 'application/sdp',
            Location: '/whep/cam_4/whep/sess-gate',
          },
        }),
      ),
      http.delete('/whep/cam_4/whep/sess-gate', () => new HttpResponse(null, { status: 200 })),
    )

    const { decode } = renderPlayer({
      whepEnabled: true,
      whepIceServers: ['stun:stun.example.com:3478'],
      whepPath: '/whep/cam_{camera_id}',
      getTicket: async (_id, purpose) => `ticket-${purpose ?? 'live'}`,
    })

    const socket = await liveSocket()
    await waitFor(() => expect(MockRTCPeerConnection.instances[0]?.remoteDescription?.type).toBe('answer'))
    const pc = MockRTCPeerConnection.instances[0]
    const video = screen.getByTestId('whep-video') as HTMLVideoElement

    // Attach media track via ontrack: WS JPEG must STILL remain active before first decoded frame!
    act(() => {
      pc.emitTrack()
    })
    expect(video.srcObject).not.toBeNull()
    expect(video.className).toContain('opacity-0')
    expect(screen.queryByTestId('live-transport-badge')).toBeNull()

    // Firing loadeddata with videoWidth === 0 must NOT unlock WebRTC handoff
    setVideoMetrics(video, 0, 0, 1)
    fireEvent(video, new Event('loadeddata'))
    const now = Date.now() / 1000
    act(() => {
      socket.message(frame(1, now))
    })
    await waitFor(() => expect(decode).toHaveBeenCalledTimes(1))
    expect(screen.queryByTestId('live-transport-badge')).toBeNull()
    expect(video.className).toContain('opacity-0')

    // Confirm first decoded frame (videoWidth > 0 && readyState >= 2): NOW switch to WebRTC!
    setVideoMetrics(video, 1280, 720, 2)
    fireEvent(video, new Event('loadeddata'))

    const badge = await screen.findByTestId('live-transport-badge')
    expect(badge).toHaveTextContent('WebRTC')
    expect(video.className).toContain('opacity-100')

    // Subsequent WS JPEG frames are suppressed while JSON AI packets still flow into the HUD
    act(() => {
      socket.message(frame(2, now + 0.06))
      socket.message(perception(2, now + 0.06))
    })
    await new Promise((resolve) => setTimeout(resolve, 60))
    expect(decode).toHaveBeenCalledTimes(1)
    const hud = screen.getByRole('group', { name: 'AI Vision status' })
    await waitFor(() => expect(within(hud).getByText(/AI 10\.0 fps/)).toBeInTheDocument(), { timeout: 2000 })
  })

  it('uses requestVideoFrameCallback for the first-decoded-frame gate when supported by the browser', async () => {
    server.use(
      http.post('/whep/cam_4/whep', () =>
        new HttpResponse('v=0\r\ns=answer\r\n', {
          status: 201,
          headers: { 'Content-Type': 'application/sdp', Location: '/whep/cam_4/whep/sess-rvfc' },
        }),
      ),
      http.delete('/whep/cam_4/whep/sess-rvfc', () => new HttpResponse(null, { status: 200 })),
    )

    let rvfcCb: (() => void) | null = null
    renderPlayer({
      whepEnabled: true,
      whepPath: '/whep/cam_{camera_id}',
      getTicket: async (_id, purpose) => `ticket-${purpose ?? 'live'}`,
    })
    const video = screen.getByTestId('whep-video') as HTMLVideoElement & {
      requestVideoFrameCallback?: (cb: () => void) => number
      cancelVideoFrameCallback?: (id: number) => void
    }
    video.requestVideoFrameCallback = vi.fn((cb: () => void) => {
      rvfcCb = cb
      return 42
    })
    video.cancelVideoFrameCallback = vi.fn()

    await waitFor(() => expect(MockRTCPeerConnection.instances[0]?.remoteDescription?.type).toBe('answer'))
    act(() => {
      MockRTCPeerConnection.instances[0].emitTrack()
    })

    // Even if loadeddata fires early, RVFC must gate the switch until the frame is actually presented
    setVideoMetrics(video, 1280, 720, 2)
    fireEvent(video, new Event('loadeddata'))
    expect(screen.queryByTestId('live-transport-badge')).toBeNull()
    expect(rvfcCb).not.toBeNull()

    act(() => {
      rvfcCb?.()
    })
    expect(await screen.findByTestId('live-transport-badge')).toHaveTextContent('WebRTC')
  })

  it('falls back cleanly to WS Fallback on HTTP 503 without suppressing WS JPEG frames', async () => {
    server.use(
      http.post('/whep/cam_4/whep', () =>
        new HttpResponse('Service Unavailable', { status: 503 }),
      ),
    )

    const { decode } = renderPlayer({
      whepEnabled: true,
      whepPath: '/whep/cam_{camera_id}',
      getTicket: async (_id, purpose) => `ticket-${purpose ?? 'live'}`,
    })

    const socket = await liveSocket()
    const badge = await screen.findByTestId('live-transport-badge')
    expect(badge).toHaveTextContent('WS Fallback')
    expect(MockRTCPeerConnection.instances[0]?.closed).toBe(true)

    const now = Date.now() / 1000
    act(() => {
      socket.message(frame(1, now))
    })
    await waitFor(() => expect(decode).toHaveBeenCalledTimes(1))
  })

  it('falls back to WS Fallback on first-frame stall timeout and deletes the WHEP session', async () => {
    const deletedUrls: string[] = []
    server.use(
      http.post('/whep/cam_4/whep', () =>
        new HttpResponse('v=0\r\ns=answer\r\n', {
          status: 201,
          headers: { 'Content-Type': 'application/sdp', Location: '/whep/cam_4/whep/sess-stall' },
        }),
      ),
      http.delete('/whep/cam_4/whep/sess-stall', ({ request }) => {
        deletedUrls.push(request.url)
        return new HttpResponse(null, { status: 200 })
      }),
    )

    const { decode } = renderPlayer({
      whepEnabled: true,
      whepPath: '/whep/cam_{camera_id}',
      whepTimeoutMs: 120,
      getTicket: async (_id, purpose) => `ticket-${purpose ?? 'live'}`,
    })

    const socket = await liveSocket()
    const badge = await screen.findByTestId('live-transport-badge', {}, { timeout: 1500 })
    expect(badge).toHaveTextContent('WS Fallback')
    await waitFor(() => expect(deletedUrls.length).toBe(1))
    expect(MockRTCPeerConnection.instances[0]?.closed).toBe(true)

    act(() => {
      socket.message(frame(1, Date.now() / 1000))
    })
    await waitFor(() => expect(decode).toHaveBeenCalledTimes(1))
  })

  it('falls back immediately to WS Fallback when ICE transitions to failed or disconnected after WebRTC is live', async () => {
    const deletedUrls: string[] = []
    server.use(
      http.post('/whep/cam_4/whep', () =>
        new HttpResponse('v=0\r\ns=answer\r\n', {
          status: 201,
          headers: { 'Content-Type': 'application/sdp', Location: '/whep/cam_4/whep/sess-ice-fail' },
        }),
      ),
      http.delete('/whep/cam_4/whep/sess-ice-fail', ({ request }) => {
        deletedUrls.push(request.url)
        return new HttpResponse(null, { status: 200 })
      }),
    )

    const { decode, unmount } = renderPlayer({
      whepEnabled: true,
      whepPath: '/whep/cam_{camera_id}',
      getTicket: async (_id, purpose) => `ticket-${purpose ?? 'live'}`,
    })

    const socket = await liveSocket()
    await waitFor(() => expect(MockRTCPeerConnection.instances[0]?.remoteDescription?.type).toBe('answer'))
    const pc = MockRTCPeerConnection.instances[0]
    const video = screen.getByTestId('whep-video') as HTMLVideoElement

    act(() => {
      pc.emitTrack()
    })
    setVideoMetrics(video, 1280, 720, 2)
    fireEvent(video, new Event('loadeddata'))
    expect(await screen.findByTestId('live-transport-badge')).toHaveTextContent('WebRTC')

    // Simulate ICE failure mid-stream: must tear down WHEP, clear video, and resume WS JPEG decoding
    act(() => {
      pc.setIceConnectionState('failed')
    })

    await waitFor(() => expect(screen.getByTestId('live-transport-badge')).toHaveTextContent('WS Fallback'))
    expect(pc.closed).toBe(true)
    expect(video.srcObject).toBeNull()
    expect(video.className).toContain('opacity-0')
    await waitFor(() => expect(deletedUrls.length).toBe(1))

    act(() => {
      socket.message(frame(3, Date.now() / 1000))
    })
    await waitFor(() => expect(decode).toHaveBeenCalledTimes(1))
    unmount()

    // Also verify `disconnected` triggers immediate fallback
    renderPlayer({
      whepEnabled: true,
      whepPath: '/whep/cam_{camera_id}',
      getTicket: async (_id, purpose) => `ticket-${purpose ?? 'live'}`,
    })
    await waitFor(() => expect(MockRTCPeerConnection.instances.length).toBe(2))
    const pc2 = MockRTCPeerConnection.instances[1]
    await waitFor(() => expect(pc2.remoteDescription?.type).toBe('answer'))
    act(() => {
      pc2.setIceConnectionState('disconnected')
    })
    await waitFor(() => expect(screen.getByTestId('live-transport-badge')).toHaveTextContent('WS Fallback'))
    expect(pc2.closed).toBe(true)
  })

  it('waits for ICE gathering completion before posting offer, sends trickle-ICE PATCH, and DELETE + pc.close() on unmount', async () => {
    const postUrls: string[] = []
    const patches: Array<{ url: string; contentType: string | null; ifMatch: string | null; body: string }> = []
    const deletes: string[] = []
    server.use(
      http.post('/whep/cam_4/whep', ({ request }) => {
        postUrls.push(request.url)
        return new HttpResponse('v=0\r\ns=answer\r\n', {
          status: 201,
          headers: {
            'Content-Type': 'application/sdp',
            Location: '/whep/cam_4/whep/sess-trickle',
            ETag: '"etag-1"',
          },
        })
      }),
      http.patch('/whep/cam_4/whep/sess-trickle', async ({ request }) => {
        patches.push({
          url: request.url,
          contentType: request.headers.get('content-type'),
          ifMatch: request.headers.get('if-match'),
          body: await request.text(),
        })
        return new HttpResponse(null, { status: 204 })
      }),
      http.delete('/whep/cam_4/whep/sess-trickle', ({ request }) => {
        deletes.push(request.url)
        return new HttpResponse(null, { status: 200 })
      }),
    )

    class GatheringMockPC extends MockRTCPeerConnection {
      override async setLocalDescription(desc: RTCSessionDescriptionInit): Promise<void> {
        this.localDescription = desc
        this.iceGatheringState = 'gathering'
      }
    }
    globalThis.RTCPeerConnection = GatheringMockPC as unknown as typeof RTCPeerConnection

    const { unmount } = renderPlayer({
      whepEnabled: true,
      whepPath: '/whep/cam_{camera_id}',
      getTicket: async (_id, purpose) => `ticket-${purpose ?? 'live'}`,
    })

    await waitFor(() => expect(MockRTCPeerConnection.instances.length).toBe(1))
    const pc = MockRTCPeerConnection.instances[0]
    await waitFor(() => expect(pc.localDescription).not.toBeNull())
    // Offer MUST NOT be posted while ICE gathering is still in progress
    await new Promise((resolve) => setTimeout(resolve, 40))
    expect(postUrls.length).toBe(0)

    // Signal end-of-candidates (null candidate) to complete ICE gathering
    act(() => {
      pc.iceGatheringState = 'complete'
      pc.onicecandidate?.({ candidate: null } as RTCPeerConnectionIceEvent)
    })

    await waitFor(() => expect(pc.remoteDescription?.type).toBe('answer'))
    expect(postUrls.length).toBe(1)

    act(() => {
      pc.emitCandidate('candidate:1 1 UDP 2122252543 192.168.1.20 54321 typ host', '0')
    })

    await waitFor(() => expect(patches.length).toBe(1))
    expect(patches[0].contentType).toBe('application/trickle-ice-sdpfrag')
    expect(patches[0].ifMatch).toBe('"etag-1"')
    expect(patches[0].body).toContain('a=ice-ufrag:ufrag123')
    expect(patches[0].body).toContain('a=ice-pwd:pwd4567890123456789012')
    expect(patches[0].body).toContain('a=mid:0')
    expect(patches[0].body).toContain('a=candidate:1 1 UDP 2122252543 192.168.1.20 54321 typ host')

    unmount()
    expect(pc.closed).toBe(true)
    await waitFor(() => expect(deletes.length).toBe(1))
  })
})
