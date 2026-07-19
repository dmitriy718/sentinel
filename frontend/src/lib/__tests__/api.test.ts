import { describe, it, expect, beforeEach } from 'vitest'
import api from '../api'

interface TestRequestConfig {
  headers: Record<string, string>
}

type RequestInterceptor = {
  fulfilled?: (config: TestRequestConfig) => TestRequestConfig | Promise<TestRequestConfig>
}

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

  it('adds auth header when token exists', async () => {
    localStorage.setItem('token', 'my-token')
    const handlers = api.interceptors.request.handlers as unknown as RequestInterceptor[]
    const config = await handlers[0]!.fulfilled!({
      headers: {} as Record<string, string>,
    })
    expect(config.headers.Authorization).toBe('Bearer my-token')
  })

  it('omits auth header when no token', async () => {
    const handlers = api.interceptors.request.handlers as unknown as RequestInterceptor[]
    const config = await handlers[0]!.fulfilled!({
      headers: {} as Record<string, string>,
    })
    expect(config.headers.Authorization).toBeUndefined()
  })

  it('clears token on 401 response', async () => {
    localStorage.setItem('token', 'stale-token')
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

    expect(localStorage.getItem('token')).toBeNull()
  })

  it('propagates non-401 errors', async () => {
    const handlers = api.interceptors.response.handlers as unknown as ResponseInterceptor[]
    const errorHandler = handlers[0]!.rejected!
    const error = { response: { status: 500 } }

    await expect(errorHandler(error)).rejects.toEqual(error)
    localStorage.setItem('token', 'valid')
    try {
      await errorHandler(error)
    } catch {
      // expected
    }
    expect(localStorage.getItem('token')).toBe('valid')
  })
})
