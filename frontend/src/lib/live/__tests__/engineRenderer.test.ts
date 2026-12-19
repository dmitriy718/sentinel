import { describe, expect, it, vi } from 'vitest'
import { LiveEngine } from '../engine'
import { alignSkeletonToBoxes } from '../overlayMath'
import { effectiveMode, renderOverlay, type OverlayOptions, type OverlayState } from '../renderer'
import type { PatternSkeleton, PerceptionPacket } from '../protocol'

function packet(seq: number, ts: number, objs: PerceptionPacket['objs'], extra: Partial<PerceptionPacket> = {}): PerceptionPacket {
  return { t: 'p', seq, ts, w: 1280, h: 720, ms: 6.2, fps: 10, objs, zones: [], focus: [], ...extra }
}

const person = (id: number, x = 100, v: [number, number] = [0, 0]) => ({
  id, c: 'person', p: 0.9, b: [x, 100, x + 100, 300] as [number, number, number, number], age: 4, v,
})

class FakeImage {
  closed = false
  close = () => {
    this.closed = true
  }
}

describe('LiveEngine', () => {
  it('delays frames by the jitter buffer and closes frames it no longer needs', () => {
    const engine = new LiveEngine<FakeImage>()
    const images = [new FakeImage(), new FakeImage(), new FakeImage()]
    engine.addFrame(1, 10.0, images[0], 1280, 720, 0)
    engine.addFrame(2, 10.066, images[1], 1280, 720, 66)
    engine.addFrame(3, 10.133, images[2], 1280, 720, 133)
    expect(engine.selectFrame(50)).toBeNull() // default 100 ms buffer
    expect(engine.selectFrame(170)?.seq).toBe(2)
    expect(images[0].closed).toBe(true)
    expect(engine.selectFrame(240)?.seq).toBe(3)
    expect(images[1].closed).toBe(true)
    expect(images[2].closed).toBe(false)
  })

  it('learns the metadata latency for the jitter buffer', () => {
    const engine = new LiveEngine<FakeImage>()
    for (let seq = 1; seq <= 10; seq += 1) {
      engine.addFrame(seq, seq / 10, new FakeImage(), 1280, 720, seq * 100)
      engine.addPacket(packet(seq, seq / 10, []), seq * 100 + 40)
    }
    expect(engine.jitterMs).toBe(40)
  })

  it('enters AI-stale state only when detector metadata stops, keeping facesStale and relayDown separate', () => {
    const engine = new LiveEngine<FakeImage>()
    engine.addPacket(packet(1, 1, [person(1)]), 1000)
    expect(engine.isStale(1500)).toBe(false)
    expect(engine.isStale(2100)).toBe(true)
    engine.addPacket(packet(2, 1.1, [person(1)]), 2100)
    expect(engine.isStale(2200)).toBe(false)
    engine.addPacket({ t: 's', faces: 'stale', relay: 'down' }, 2200)
    expect(engine.facesStale).toBe(true)
    expect(engine.relayDown).toBe(true)
    expect(engine.isStale(2200)).toBe(false)
    const snap = engine.snapshot(2200)
    expect(snap.stale).toBe(false)
    expect(snap.facesStale).toBe(true)
    expect(snap.relayDown).toBe(true)
    engine.addPacket({ t: 's', detector: 'stale' }, 2210)
    expect(engine.isStale(2210)).toBe(true)
  })

  it('fires each critical alert shockwave only once', () => {
    const engine = new LiveEngine<FakeImage>()
    expect(engine.consumeShockwave('e1')).toBe(true)
    expect(engine.consumeShockwave('e1')).toBe(false)
    expect(engine.consumeShockwave('e2')).toBe(true)
  })

  it('tracks receive rate, ribbon and event ticks', () => {
    const engine = new LiveEngine<FakeImage>()
    for (let i = 0; i < 30; i += 1) engine.addFrame(i + 1, i / 15, new FakeImage(), 1, 1, i * 66)
    expect(engine.receiveRate(30 * 66)).toBeGreaterThan(14)
    engine.addPacket(packet(1, 100, [person(1), person(2)]), 0)
    engine.addPacket({ t: 'e', kind: 'alert', seq: 1, ts: 100, id: 1, sev: 'high', type: 'intrusion', text: 'ALERT · Intrusion', event: 'x', flood: false }, 0)
    expect(engine.ribbon[0].people).toBe(2)
    expect(engine.ticks).toEqual([{ ts: 100, kind: 'alert' }])
  })
})

// ── renderer ──────────────────────────────────────────────────────────────

function mockContext() {
  const calls: Array<{ name: string; args: unknown[] }> = []
  const record = (name: string) => (...args: unknown[]) => {
    calls.push({ name, args })
  }
  const gradient = { addColorStop: vi.fn() }
  const ctx = {
    calls,
    clearRect: record('clearRect'), drawImage: record('drawImage'), fillRect: record('fillRect'),
    strokeRect: record('strokeRect'), beginPath: record('beginPath'), moveTo: record('moveTo'),
    lineTo: record('lineTo'), closePath: record('closePath'), stroke: record('stroke'), fill: record('fill'),
    arc: record('arc'), setLineDash: record('setLineDash'), fillText: record('fillText'),
    measureText: (text: string) => ({ width: text.length * 6 }),
    createRadialGradient: (...args: unknown[]) => {
      calls.push({ name: 'createRadialGradient', args })
      return gradient
    },
    set fillStyle(_v: unknown) {}, set strokeStyle(_v: unknown) {}, set lineWidth(_v: unknown) {},
    set font(_v: unknown) {}, set shadowColor(_v: unknown) {}, set shadowBlur(_v: unknown) {},
  }
  return ctx
}

function state(engine: LiveEngine<FakeImage>): OverlayState {
  return {
    shockwaves: new Map(),
    firstSeen: (id, now) => engine.firstSeenAt(id, now),
    trail: (id) => engine.trail(id),
    consumeShockwave: (event) => engine.consumeShockwave(event),
  }
}

function options(extra: Partial<OverlayOptions> = {}): OverlayOptions {
  return {
    mode: 'analyst', reducedMotion: false,
    toggles: { boxes: true, trails: true, faces: true, zones: true },
    highlightTrack: null,
    zones: [{ id: 2, name: 'Lobby', zone_type: 'restricted', polygon: [[0, 0], [0.5, 0], [0.5, 1], [0, 1]] }],
    now: 1000, width: 640, height: 360, ...extra,
  }
}

function sceneEngine() {
  const engine = new LiveEngine<FakeImage>()
  engine.addFrame(5, 10.0, new FakeImage(), 1280, 720, 0)
  engine.addPacket(packet(5, 10.0, [person(3, 100, [400, 0])], { zones: [{ id: 2, hit: [3] }], focus: [3] }), 10)
  engine.addPacket({ t: 'f', seq: 5, ts: 10, id: 3, st: 'known', band: 'strong', fb: [0.3, 0.02, 0.4, 0.2], q: 0.8, n: '2/3', provisional: true, label: 'Visitor 2' }, 10)
  engine.addPacket({ t: 'e', kind: 'alert', seq: 5, ts: 10, id: 3, sev: 'critical', type: 'intrusion', text: 'ALERT · Intrusion · Lobby', event: 'evt-1', flood: false }, 10)
  return engine
}

const texts = (ctx: ReturnType<typeof mockContext>) =>
  ctx.calls.filter((c) => c.name === 'fillText').map((c) => String(c.args[0]))

describe('renderOverlay', () => {
  it('draws video, zone glow, reticles, heading, card and one critical shockwave in Analyst mode', () => {
    const engine = sceneEngine()
    const ctx = mockContext()
    const overlayState = state(engine)
    const drawn = renderOverlay(ctx as unknown as CanvasRenderingContext2D, engine.snapshot(200), options(), overlayState)
    expect(drawn.map((d) => d.id)).toEqual([3])
    expect(ctx.calls.some((c) => c.name === 'drawImage')).toBe(true)
    const shown = texts(ctx)
    expect(shown).toContain('Lobby')
    expect(shown.some((t) => t.startsWith('PERSON #3'))).toBe(true)
    expect(shown).toContain('heading')
    expect(shown).toContain('Visitor 2')
    expect(shown).toContain('auto-enrolled · unverified')
    expect(shown.join(' ')).not.toMatch(/%/)
    expect(overlayState.shockwaves.has('evt-1')).toBe(true)
    // A second render does not start another shockwave for the same alert.
    const again = state(engine)
    renderOverlay(mockContext() as unknown as CanvasRenderingContext2D, engine.snapshot(300), options({ now: 1100 }), again)
    expect(again.shockwaves.has('evt-1')).toBe(false)
  })

  it('reduced motion forces Guard: no shockwave, vignette, trails or heading; static red outline instead', () => {
    const engine = sceneEngine()
    const ctx = mockContext()
    const overlayState = state(engine)
    renderOverlay(ctx as unknown as CanvasRenderingContext2D, engine.snapshot(200), options({ reducedMotion: true }), overlayState)
    expect(effectiveMode('analyst', true)).toBe('guard')
    expect(overlayState.shockwaves.size).toBe(0)
    expect(ctx.calls.some((c) => c.name === 'createRadialGradient')).toBe(false)
    expect(texts(ctx)).not.toContain('heading')
    expect(ctx.calls.some((c) => c.name === 'strokeRect')).toBe(true)
  })

  it('Cinematic never shows names or ids', () => {
    const engine = sceneEngine()
    const ctx = mockContext()
    renderOverlay(ctx as unknown as CanvasRenderingContext2D, engine.snapshot(200), options({ mode: 'cinematic' }), state(engine))
    const shown = texts(ctx).join(' | ')
    expect(shown).not.toContain('Visitor 2')
    expect(shown).not.toContain('#3')
    expect(shown).toContain('known person')
  })

  it('draws predicted boxes with dashed corners', () => {
    const engine = new LiveEngine<FakeImage>()
    engine.addFrame(9, 10.2, new FakeImage(), 1280, 720, 0)
    engine.addPacket(packet(5, 10.0, [person(4)]), 0)
    const ctx = mockContext()
    renderOverlay(ctx as unknown as CanvasRenderingContext2D, engine.snapshot(200), options({ mode: 'guard' }), state(engine))
    expect(ctx.calls.some((c) => c.name === 'setLineDash' && JSON.stringify(c.args[0]) === '[4,4]')).toBe(true)
  })

  it('renders 20 tracks within the 2 ms frame budget', () => {
    const engine = new LiveEngine<FakeImage>()
    engine.addFrame(1, 10, new FakeImage(), 1280, 720, 0)
    engine.addPacket(packet(1, 10, Array.from({ length: 20 }, (_, i) => person(i + 1, i * 50, [30, 10]))), 0)
    const ctx = mockContext()
    const overlayState = state(engine)
    const snapshot = engine.snapshot(200)
    for (let i = 0; i < 20; i += 1) {
      renderOverlay(ctx as unknown as CanvasRenderingContext2D, snapshot, options({ now: 1000 + i }), overlayState)
    }
    const runs = 200
    const started = performance.now()
    for (let i = 0; i < runs; i += 1) {
      ctx.calls.length = 0
      renderOverlay(ctx as unknown as CanvasRenderingContext2D, snapshot, options({ now: 2000 + i }), overlayState)
    }
    expect((performance.now() - started) / runs).toBeLessThan(2)
  })

  it('draws box-aligned COCO-17 skeletons and group halos without joining face identities or percentages', () => {
    const kps: Array<[number, number, number]> = Array.from({ length: 17 }, (_, i) => [
      110 + i * 3,
      120 + i * 8,
      i === 4 ? 2 : 7, // keypoint 4 has c=2 (<3), so it must be masked
    ])
    const sk: PatternSkeleton = { b: [100, 100, 200, 300], k: kps }
    // Verify box-only alignment shifts keypoints when the current person box shifted +20px X
    const aligned = alignSkeletonToBoxes(sk, [[120, 100, 220, 300]])
    expect(aligned[0][0]).toBeCloseTo(130, 3)
    expect(aligned[4]).toEqual([0, 0, 0]) // c < 3 masked

    const engine = new LiveEngine<FakeImage>()
    engine.addFrame(5, 10.0, new FakeImage(), 1280, 720, 0)
    engine.addPacket(
      packet(5, 10.0, [person(3, 120, [0, 0])], {
        pt: {
          sk: [sk],
          inactive: ['contact_impulse'],
          risk: 0.81,
          stage: 'welfare',
          groups: [{ b: [115, 95, 225, 310], pattern: 'person_down', level: 'high' }],
        },
      }),
      10,
    )
    // Add an identified face on track 3; the pattern halo MUST NOT display "Dana Reyes" when faces toggle is off
    engine.addPacket(
      { t: 'f', seq: 5, ts: 10, id: 3, st: 'known', band: 'strong', fb: [0.3, 0.02, 0.4, 0.2], q: 0.9, n: '3/3', provisional: false, label: 'Dana Reyes' },
      10,
    )
    const ctx = mockContext()
    renderOverlay(
      ctx as unknown as CanvasRenderingContext2D,
      engine.snapshot(200),
      options({ mode: 'guard', toggles: { boxes: false, trails: false, faces: false, patterns: true, zones: false } }),
      state(engine),
    )
    const shown = texts(ctx)
    expect(shown.some((t) => t.includes('Welfare check') && t.includes('Person down — welfare check'))).toBe(true)
    expect(shown.join(' ')).not.toContain('Dana Reyes')
    expect(shown.join(' ')).not.toMatch(/%/)
    expect(ctx.calls.some((c) => c.name === 'arc')).toBe(true)
    expect(ctx.calls.some((c) => c.name === 'lineTo')).toBe(true)

    // Turning off the Patterns layer hides skeletons and pattern group halos
    const ctxOff = mockContext()
    renderOverlay(
      ctxOff as unknown as CanvasRenderingContext2D,
      engine.snapshot(200),
      options({ mode: 'guard', toggles: { boxes: false, trails: false, faces: false, patterns: false, zones: false } }),
      state(engine),
    )
    expect(texts(ctxOff)).toEqual([])
    expect(ctxOff.calls.some((c) => c.name === 'arc')).toBe(false)
  })

  it('skips drawing the WS JPEG base frame when skipVideoFrame is true (WHEP video active beneath) while still rendering AI overlays', () => {
    const engine = sceneEngine()
    const ctx = mockContext()
    const drawn = renderOverlay(
      ctx as unknown as CanvasRenderingContext2D,
      engine.snapshot(200),
      options({ skipVideoFrame: true, videoWidth: 1280, videoHeight: 720 }),
      state(engine),
    )
    expect(ctx.calls.some((c) => c.name === 'clearRect')).toBe(true)
    expect(ctx.calls.some((c) => c.name === 'drawImage')).toBe(false)
    expect(drawn.map((d) => d.id)).toEqual([3])
    expect(texts(ctx).some((t) => t.startsWith('PERSON #3'))).toBe(true)
  })
})
