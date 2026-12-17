import { describe, expect, it } from 'vitest'
import {
  addRibbonSample,
  confidenceSegments,
  containRect,
  dropTimeoutMs,
  extrapolationOffset,
  formatDwell,
  hitTest,
  isAiStale,
  jitterDelayMs,
  lockOnScale,
  mapBox,
  packetIntervalMs,
  resolveSeiPtsSync,
  resolveTracks,
  staleTimeoutMs,
  trackColor,
} from '../overlayMath'
import type { PerceptionPacket } from '../protocol'

function packet(ts: number, objs: Array<Partial<PerceptionPacket['objs'][number]> & { id: number }>, extra: Partial<PerceptionPacket> = {}): PerceptionPacket {
  return {
    t: 'p', seq: Math.round(ts * 10), ts, w: 1280, h: 720, ms: 6, fps: 10,
    objs: objs.map((o) => ({ c: 'person', p: 0.9, b: [100, 100, 200, 300], age: 1, v: [0, 0], ...o })),
    zones: [], focus: [], ...extra,
  }
}

describe('overlay math', () => {
  it('interpolates between the packets around the frame time', () => {
    const packets = [
      packet(10.0, [{ id: 1, b: [100, 100, 200, 300] }]),
      packet(10.1, [{ id: 1, b: [120, 100, 220, 300] }]),
    ]
    const [track] = resolveTracks(packets, 10.05, { packetIntervalMs: 100 })
    expect(track.box[0]).toBeCloseTo(110)
    expect(track.box[2]).toBeCloseTo(210)
    expect(track.predicted).toBe(false)
  })

  it('extrapolates past the newest packet, capped at half a box width and decaying', () => {
    const packets = [packet(10.0, [{ id: 1, b: [100, 100, 200, 300], v: [10000, 0] }])]
    const [track] = resolveTracks(packets, 10.2, { packetIntervalMs: 100 })
    expect(track.predicted).toBe(true)
    expect(track.box[0] - 100).toBeLessThanOrEqual(50 + 1e-9) // 0.5 × width 100
    // Slow motion: velocity decays to zero over the drop window (300 ms).
    const [dx] = extrapolationOffset([100, 0], 1000, 300, 1000)
    expect(dx).toBeCloseTo(100 * 0.15) // v·T/2
    const [early] = extrapolationOffset([100, 0], 100, 300, 1000)
    expect(early).toBeCloseTo(100 * (0.1 - 0.01 / 0.6))
  })

  it('drops a box after max(300 ms, 2× packet interval) without confirmation', () => {
    expect(dropTimeoutMs(50)).toBe(300)
    expect(dropTimeoutMs(400)).toBe(800)
    const packets = [packet(10.0, [{ id: 1 }])]
    expect(resolveTracks(packets, 10.29, { packetIntervalMs: 100 })).toHaveLength(1)
    expect(resolveTracks(packets, 10.31, { packetIntervalMs: 100 })).toHaveLength(0)
    expect(resolveTracks(packets, 10.7, { packetIntervalMs: 400 })).toHaveLength(1)
  })

  it('does not show a new track before its first packet', () => {
    const packets = [packet(10.0, []), packet(10.1, [{ id: 7 }])]
    expect(resolveTracks(packets, 10.05, { packetIntervalMs: 100 })).toHaveLength(0)
    expect(resolveTracks(packets, 10.1, { packetIntervalMs: 100 })).toHaveLength(1)
  })

  it('stops extrapolating when AI is stale', () => {
    const packets = [packet(10.0, [{ id: 1, v: [500, 0] }])]
    const [track] = resolveTracks(packets, 10.2, { packetIntervalMs: 100, stale: true })
    expect(track.box[0]).toBe(100)
  })

  it('scales the AI-stale timeout with the packet interval (1 s floor)', () => {
    expect(staleTimeoutMs(100)).toBe(1000)
    expect(staleTimeoutMs(900)).toBe(1800)
    expect(isAiStale(2001, 1000, 100)).toBe(true)
    expect(isAiStale(1999, 1000, 100)).toBe(false)
    expect(isAiStale(5000, null, 100)).toBe(false)
  })

  it('sizes the jitter buffer from p95 metadata latency, capped at 200 ms', () => {
    expect(jitterDelayMs([])).toBe(100)
    expect(jitterDelayMs([20, 30, 40, 50, 60, 70, 80, 90, 100, 110])).toBe(110)
    expect(jitterDelayMs([500, 600, 700])).toBe(200)
  })

  it('measures the packet interval in capture time', () => {
    expect(packetIntervalMs([packet(1, []), packet(1.1, []), packet(1.2, [])])).toBeCloseTo(100)
    expect(packetIntervalMs([])).toBe(100)
  })

  it('maps boxes through object-fit contain and hit-tests them', () => {
    const rect = containRect(1280, 720, 640, 480)
    expect(rect).toEqual({ x: 0, y: 60, w: 640, h: 360 })
    const box = mapBox([640, 360, 1280, 720], 1280, 720, rect)
    expect(box).toEqual([320, 240, 640, 420])
    expect(hitTest([{ id: 3, box }], 400, 300)).toBe(3)
    expect(hitTest([{ id: 3, box }], 10, 10)).toBeNull()
  })

  it('presents scores, dwell and track colors without percentages', () => {
    expect(confidenceSegments(0.91)).toBe(5)
    expect(confidenceSegments(0.42)).toBe(2)
    expect(confidenceSegments(0.01)).toBe(1)
    expect(confidenceSegments(0)).toBe(0)
    expect(formatDwell(14.2)).toBe('0:14')
    expect(formatDwell(3725)).toBe('1:02:05')
    expect(trackColor(3)).toBe(trackColor(3))
    expect(trackColor(3)).toMatch(/^#[0-9a-f]{6}$/)
  })

  it('animates lock-on only when motion is allowed', () => {
    expect(lockOnScale(0, true)).toBeCloseTo(1.4)
    expect(lockOnScale(220, true)).toBe(1)
    expect(lockOnScale(0, false)).toBe(1)
  })

  it('buckets the 5-minute ribbon', () => {
    let buckets = addRibbonSample([], 1000, 2)
    buckets = addRibbonSample(buckets, 1002, 3)
    buckets = addRibbonSample(buckets, 1006, 1)
    expect(buckets).toEqual([{ start: 1000, people: 3 }, { start: 1005, people: 1 }])
    buckets = addRibbonSample(buckets, 1400, 0)
    expect(buckets).toEqual([{ start: 1400, people: 0 }])
  })

  it('aligns SEI monotonic PTS to perception timestamps within maxSkewMs', () => {
    const sync = resolveSeiPtsSync(1_000_120_000_000, [999.8, 1000.1, 1000.4], 150)
    expect(sync.matchedTs).toBe(1000.1)
    expect(sync.skewMs).toBeCloseTo(20, 4)

    const outOfWindow = resolveSeiPtsSync(1_000_900_000_000, [1000.1], 150)
    expect(outOfWindow.matchedTs).toBeNull()
  })
})
