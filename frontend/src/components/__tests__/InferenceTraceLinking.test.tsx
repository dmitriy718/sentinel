import { describe, expect, it } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { useEffect } from 'react'
import { server } from '../../test/mocks/server'
import InferenceTracePanel from '../InferenceTracePanel'
import LiveLinkProvider from '../live/LiveLinkProvider'
import { useLiveLink } from '../live/liveLinkContext'
import { trackColor } from '@/lib/live/overlayMath'

function entry(id: string, stage: string, message: string, data: Record<string, unknown> | null = null) {
  return { id, ts: '2026-12-14T07:40:01.123Z', stage, message, data }
}

function HoverProbe() {
  const link = useLiveLink()
  return <output data-testid="hovered">{link?.hoveredTrack ?? 'none'}</output>
}

function Watching() {
  const link = useLiveLink()
  useEffect(() => {
    link?.setWatching([{ id: 3, cls: 'person', dwell: 14, zones: ['Lobby'], identity: 'Known', identityNote: null, predicted: false }])
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  return null
}

function useTrace(entries: ReturnType<typeof entry>[], seen: string[] = []) {
  server.use(
    http.get('/api/inference/trace/4', ({ request }) => {
      const url = new URL(request.url)
      seen.push(url.searchParams.get('mode') ?? '')
      return HttpResponse.json({
        camera_id: 4,
        entries: url.searchParams.get('after') ? [] : entries,
        cursor: entries.length ? entries[entries.length - 1].id : null,
        inference: { state: 'running', device: 'GPU' },
        models: [{ stage: 'detect', name: 'yolov8s', available: true }],
      })
    }),
  )
}

describe('InferenceTracePanel linked with the overlay', () => {
  it('shows track color chips and links hover in both directions', async () => {
    useTrace([
      entry('1-0', 'track', 'track #3 person appeared at (0.40, 0.50)', { track: 3 }),
      entry('2-0', 'detect', 'yolov8s: 1 person (0.91)'),
    ])
    render(
      <LiveLinkProvider mode="analyst" reducedMotion={false}>
        <InferenceTracePanel cameraId={4} />
        <HoverProbe />
      </LiveLinkProvider>,
    )
    const line = (await screen.findByText(/track #3 person appeared/)).closest('[data-track]') as HTMLElement
    expect(line).toHaveAttribute('data-track', '3')
    const chip = screen.getByRole('img', { name: 'track 3' })
    expect(chip).toHaveStyle({ backgroundColor: trackColor(3) })
    await userEvent.hover(line)
    expect(screen.getByTestId('hovered')).toHaveTextContent('3')
    expect(line.className).toContain('bg-white/10')
    await userEvent.unhover(line)
    expect(screen.getByTestId('hovered')).toHaveTextContent('none')
  })

  it('filters lines by stage and asks for names only in Analyst mode', async () => {
    const seen: string[] = []
    useTrace([
      entry('1-0', 'detect', 'yolov8s: 1 person (0.91)'),
      entry('2-0', 'alert', 'ALERT intrusion (critical): person 0.91', { track: 3 }),
      entry('3-0', 'face', 'track #3 matched Known (strong, 2/3 agree)', { track: 3 }),
    ], seen)
    render(
      <LiveLinkProvider mode="guard" reducedMotion={false}>
        <InferenceTracePanel cameraId={4} />
      </LiveLinkProvider>,
    )
    expect(await screen.findByText(/ALERT intrusion/)).toBeInTheDocument()
    expect(seen[0]).toBe('guard')
    await userEvent.click(screen.getByRole('button', { name: 'detect' }))
    await waitFor(() => expect(screen.queryByText(/yolov8s: 1 person/)).toBeNull())
    expect(screen.getByRole('button', { name: 'detect' })).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByText(/matched Known/)).toBeInTheDocument()
  })

  it('renders the "Now watching" strip from overlay tracks', async () => {
    useTrace([])
    render(
      <LiveLinkProvider mode="guard" reducedMotion>
        <Watching />
        <InferenceTracePanel cameraId={4} />
      </LiveLinkProvider>,
    )
    expect(await screen.findByText('Now watching')).toBeInTheDocument()
    const card = await screen.findByLabelText(/PERSON #3, 0:14, Lobby, Known/)
    expect(card).toBeInTheDocument()
  })
})
