import { describe, expect, it } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { server } from '../../test/mocks/server'
import InferenceTracePanel from '../InferenceTracePanel'

const models = [
  { stage: 'detect', name: 'yolov8s', available: true },
  { stage: 'face', name: 'face recognition', available: false },
  { stage: 'pattern', name: 'precursor patterns', available: false },
]

function entry(id: string, stage: string, message: string) {
  return { id, ts: '2026-12-14T07:40:01.123Z', stage, message, data: null }
}

describe('InferenceTracePanel', () => {
  it('streams real trace lines incrementally using the cursor', async () => {
    const seenCursors: Array<string | null> = []
    server.use(
      http.get('/api/inference/trace/4', ({ request }) => {
        const after = new URL(request.url).searchParams.get('after')
        seenCursors.push(after)
        const entries = after
          ? after === '1-0'
            ? [entry('2-0', 'alert', 'ALERT intrusion (high): person 0.91')]
            : []
          : [entry('1-0', 'detect', 'yolov8s: 1 person (0.91) · 7.8 ms on cuda:0')]
        return HttpResponse.json({
          camera_id: 4,
          entries,
          cursor: entries.length ? entries[entries.length - 1].id : after,
          inference: { state: 'running', device: 'NVIDIA GeForce RTX 5060 Laptop GPU' },
          models,
        })
      }),
    )
    render(<InferenceTracePanel cameraId={4} />)
    expect(await screen.findByText(/1 person \(0.91\)/)).toBeInTheDocument()
    expect(await screen.findByText(/ALERT intrusion/, {}, { timeout: 3000 })).toBeInTheDocument()
    expect(seenCursors[0]).toBeNull()
    expect(seenCursors).toContain('1-0')
    expect(screen.getByText('NVIDIA GeForce RTX 5060 Laptop GPU')).toBeInTheDocument()
    expect(screen.getByText(/face recognition/)).toHaveTextContent('(not running)')
    expect(screen.getByText(/precursor patterns/)).toHaveTextContent('(not running)')
    expect(screen.getByRole('log')).toBeInTheDocument()
  })

  it('can be paused and shows a retry message when the trace is unavailable', async () => {
    server.use(http.get('/api/inference/trace/5', () => HttpResponse.json({}, { status: 503 })))
    render(<InferenceTracePanel cameraId={5} />)
    expect(await screen.findByText(/Trace unavailable/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Pause trace' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Resume trace' })).toBeInTheDocument())
  })
})
