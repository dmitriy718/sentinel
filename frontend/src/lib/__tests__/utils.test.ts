import { describe, it, expect } from 'vitest'
import { cn, formatUptime, formatTimeAgo, formatPercent } from '../utils'

describe('cn()', () => {
  it('merges class names', () => {
    expect(cn('foo', 'bar')).toBe('foo bar')
  })

  it('handles conditional classes', () => {
    const isHidden = false
    expect(cn('base', isHidden && 'hidden')).toBe('base')
  })

  it('deduplicates tailwind classes', () => {
    const result = cn('px-4', 'px-8')
    expect(result).toBe('px-8')
  })
})

describe('formatUptime()', () => {
  it('formats days and hours', () => {
    expect(formatUptime(90000)).toBe('1d 1h')
  })

  it('formats zero', () => {
    expect(formatUptime(0)).toBe('0d 0h')
  })

  it('formats hours only', () => {
    expect(formatUptime(7200)).toBe('0d 2h')
  })
})

describe('formatTimeAgo()', () => {
  it('returns just now for recent', () => {
    expect(formatTimeAgo(new Date().toISOString())).toBe('Just now')
  })

  it('returns minutes ago', () => {
    const fiveMinAgo = new Date(Date.now() - 5 * 60000).toISOString()
    expect(formatTimeAgo(fiveMinAgo)).toBe('5m ago')
  })

  it('returns hours ago', () => {
    const twoHoursAgo = new Date(Date.now() - 2 * 3600000).toISOString()
    expect(formatTimeAgo(twoHoursAgo)).toBe('2h ago')
  })

  it('returns days ago', () => {
    const threeDaysAgo = new Date(Date.now() - 3 * 86400000).toISOString()
    expect(formatTimeAgo(threeDaysAgo)).toBe('3d ago')
  })
})

describe('formatPercent()', () => {
  it('formats percentage', () => {
    expect(formatPercent(85.7)).toBe('86%')
  })
})
