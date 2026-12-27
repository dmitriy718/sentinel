import { describe, it, expect, beforeEach } from 'vitest'
import api, { alerts } from '../api'
import { resolveWhepLocation } from '../live/whep'

type ResponseInterceptor = {
  rejected?: (error: unknown) => Promise<never>
}

describe('API client', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  it('has base URL /api', () => {
    expect(api.defaults.baseURL).toBe('/api')
  })

  it('uses same-origin credential cookies', () => {
    expect(api.defaults.withCredentials).toBe(true)
  })

  it('redirects to login on an unrecoverable 401 response', async () => {
    const handlers = api.interceptors.response.handlers as unknown as ResponseInterceptor[]
    const errorHandler = handlers[0]!.rejected!

    const originalHref = window.location.href
    Object.defineProperty(window, 'location', {
      writable: true,
      value: { ...window.location, href: originalHref },
    })

    try {
      await errorHandler({ response: { status: 401 } })
    } catch {
      // Expected rejection
    }

    expect(window.location.href).toContain('/login')
  })

  it('propagates non-401 errors', async () => {
    const handlers = api.interceptors.response.handlers as unknown as ResponseInterceptor[]
    const errorHandler = handlers[0]!.rejected!
    const error = { response: { status: 500 } }

    await expect(errorHandler(error)).rejects.toEqual(error)
  })

  it('passes new_status as an encoded query parameter in alerts.updateStatus', async () => {
    const seen: Array<{ url?: string; params?: Record<string, unknown> }> = []
    const origAdapter = api.defaults.adapter
    api.defaults.adapter = async (config) => {
      seen.push({ url: config.url, params: config.params as Record<string, unknown> })
      return { data: {}, status: 200, statusText: 'OK', headers: {}, config }
    }
    try {
      await alerts.updateStatus(42, 'false_positive')
    } finally {
      api.defaults.adapter = origAdapter
    }
    expect(seen).toEqual([{ url: '/alerts/42/status', params: { new_status: 'false_positive' } }])
  })
})

describe('resolveWhepLocation same-origin guard', () => {
  it('accepts relative and same-origin locations and rejects cross-origin ones', () => {
    expect(resolveWhepLocation('/whep/cam_1/whep?ticket=t', 'sess-1')).toBe('/whep/cam_1/whep/sess-1')
    expect(resolveWhepLocation('/whep/cam_1/whep?ticket=t', '/cam_1/sess-2')).toBe('/whep/cam_1/sess-2')
    expect(
      resolveWhepLocation('https://sentinel.local/whep/cam_1/whep', 'https://sentinel.local/whep/cam_1/sess-3'),
    ).toBe('https://sentinel.local/whep/cam_1/sess-3')
    expect(resolveWhepLocation('/whep/cam_1/whep', 'https://evil.example/steal')).toBeNull()
    expect(resolveWhepLocation('/whep/cam_1/whep', '//evil.example/steal')).toBeNull()
  })
})
