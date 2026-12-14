import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { CLOSE, parseFrameHeader, parsePacket } from '../protocol'
import { LiveConnection, liveSocketUrl, retryDelayForClose, TicketUnavailableError } from '../liveConnection'
import { FakeSocket, frame } from '../../../test/fakeSocket'

const flush = () => new Promise((resolve) => setTimeout(resolve, 0))

describe('live protocol', () => {
  it('parses the 16-byte little-endian frame header', () => {
    expect(parseFrameHeader(frame(1234, 1797240000.5))).toEqual({ seq: 1234, ts: 1797240000.5 })
    expect(parseFrameHeader(new ArrayBuffer(16))).toBeNull()
    expect(parsePacket('{"t":"p"}')).toEqual({ t: 'p' })
    expect(parsePacket('nope')).toBeNull()
    expect(parsePacket('[1]')).toBeNull()
  })

  it('maps close codes to retry behaviour', () => {
    expect(retryDelayForClose(CLOSE.SESSION_ENDED, 3)).toEqual({ delay: 0, status: 'reconnecting' })
    expect(retryDelayForClose(CLOSE.LIMIT, 0)).toEqual({ delay: 15000, status: 'limit' })
    expect(retryDelayForClose(CLOSE.UNAVAILABLE, 0).status).toBe('unavailable')
    expect(retryDelayForClose(CLOSE.NOT_FOUND, 0).status).toBe('not_found')
    expect(retryDelayForClose(1006, 10).delay).toBe(15000)
  })

  it('builds same-origin ws/wss URLs', () => {
    expect(liveSocketUrl(3, 'a b', { protocol: 'https:', host: 'box:8443' })).toBe('wss://box:8443/ws/live/3?ticket=a%20b')
    expect(liveSocketUrl(3, 't', { protocol: 'http:', host: 'localhost:5173' })).toBe('ws://localhost:5173/ws/live/3?ticket=t')
  })
})

describe('LiveConnection', () => {
  beforeEach(() => {
    FakeSocket.instances = []
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  function connect(getTicket = vi.fn(async () => 'ticket-1')) {
    const handlers = { onFrame: vi.fn(), onPacket: vi.fn(), onStatus: vi.fn(), receiveRate: () => 12.34 }
    const connection = new LiveConnection(7, handlers, {
      getTicket,
      createSocket: (url) => new FakeSocket(url) as unknown as WebSocket,
      location: { protocol: 'http:', host: 'test' },
    })
    return { connection, handlers, getTicket }
  }

  it('goes live on hello, tells the server the mode and relays frames and packets', async () => {
    const { connection, handlers } = connect()
    connection.setMode('analyst')
    connection.start()
    await flush()
    const socket = FakeSocket.instances[0]
    expect(socket.url).toBe('ws://test/ws/live/7?ticket=ticket-1')
    socket.open()
    socket.message({ t: 'hello', cam: 7, mode: 'guard', modes: ['guard'], names: false, expires_in: 900, max_fps: 15, role: 'viewer' })
    expect(handlers.onStatus).toHaveBeenLastCalledWith('live')
    expect(JSON.parse(socket.sent[0])).toEqual({ t: 'mode', mode: 'analyst' })
    socket.message(frame(5, 1.5))
    expect(handlers.onFrame).toHaveBeenCalledWith({ seq: 5, ts: 1.5 }, expect.any(ArrayBuffer))
    socket.message({ t: 'p', seq: 5, ts: 1.5, objs: [] })
    expect(handlers.onPacket).toHaveBeenCalledWith(expect.objectContaining({ t: 'p', seq: 5 }))
    connection.stop()
    expect(socket.closedWith).toBe(1000)
  })

  it('rolls over to a fresh ticket before the session ends without a gap', async () => {
    const tickets = ['t1', 't2']
    const { connection, handlers } = connect(vi.fn(async () => tickets.shift() ?? 'tx'))
    connection.start()
    await flush()
    const first = FakeSocket.instances[0]
    first.open()
    first.message({ t: 'hello', cam: 7 })
    first.message({ t: 's', expires_in: 30 })
    await flush()
    const second = FakeSocket.instances[1]
    expect(second.url).toContain('ticket=t2')
    second.open()
    second.message({ t: 'hello', cam: 7 })
    expect(first.closedWith).toBeNull()  // still serving video
    second.message(frame(9, 2))
    expect(first.closedWith).toBe(1000)
    expect(handlers.onFrame).toHaveBeenLastCalledWith({ seq: 9, ts: 2 }, expect.any(ArrayBuffer))
    first.serverClose(1000)  // old socket closing never triggers a reconnect
    await flush()
    expect(FakeSocket.instances).toHaveLength(2)
    connection.stop()
  })

  it('backs off on viewer limits and when tickets are unavailable', async () => {
    vi.useFakeTimers()
    const getTicket = vi.fn(async () => 'ticket')
    const { connection, handlers } = connect(getTicket)
    connection.start()
    await vi.advanceTimersByTimeAsync(0)
    FakeSocket.instances[0].serverClose(CLOSE.LIMIT)
    expect(handlers.onStatus).toHaveBeenLastCalledWith('limit')
    await vi.advanceTimersByTimeAsync(14000)
    expect(FakeSocket.instances).toHaveLength(1)
    await vi.advanceTimersByTimeAsync(1100)
    expect(FakeSocket.instances).toHaveLength(2)
    getTicket.mockRejectedValueOnce(new TicketUnavailableError(503))
    FakeSocket.instances[1].serverClose(1006)
    await vi.advanceTimersByTimeAsync(20000)
    expect(handlers.onStatus).toHaveBeenCalledWith('unavailable')
    connection.stop()
  })

  it('reports the receive rate every 2 s for adaptive quality', async () => {
    vi.useFakeTimers()
    const { connection } = connect()
    connection.start()
    await vi.advanceTimersByTimeAsync(0)
    const socket = FakeSocket.instances[0]
    socket.open()
    socket.message({ t: 'hello', cam: 7 })
    await vi.advanceTimersByTimeAsync(2000)
    expect(socket.sent.map((s) => JSON.parse(s))).toContainEqual({ t: 'rx', fps: 12.3 })
    connection.stop()
  })
})
