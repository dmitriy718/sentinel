import { describe, it, expect, beforeEach } from 'vitest'
import api from '../api'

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
})
