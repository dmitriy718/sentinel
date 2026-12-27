import { act, fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { DigitalTwin3DCanvas } from '../digital-twin/DigitalTwin3DCanvas'
import { IncidentReplayWall } from '../replay/IncidentReplayWall'

describe('F4.19 DigitalTwin3DCanvas and IncidentReplayWall', () => {
  it('renders 3D facility twin fallback cleanly in JSDOM and dispatches camera selection', () => {
    const onSelect = vi.fn()
    render(
      <DigitalTwin3DCanvas
        floorWidthM={40}
        floorHeightM={25}
        cameras={[
          { id: 1, name: 'North Gate', position: [2, 3, 1] },
          { id: 2, name: 'Loading Dock', position: [8, 3, 4] },
        ]}
        volumes={[{ id: 10, name: 'Catwalk', center: [5, 5], size: [4, 4], zMin: 2.5, zMax: 5 }]}
        selectedCameraId={1}
        onSelectCamera={onSelect}
      />,
    )
    expect(screen.getByRole('region', { name: '3D Digital Twin facility view' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Loading Dock' }))
    expect(onSelect).toHaveBeenCalledWith(2)
  })

  it('scrubs synchronized multi-camera replay timeline and switches playback rate', () => {
    render(
      <IncidentReplayWall
        title="Dock Perimeter Breach"
        cameraIds={[1, 2]}
        durationS={20}
        events={[
          { alert_id: 101, camera_id: 1, alert_type: 'intrusion', severity: 'high', offset_s: 1.0 },
          { alert_id: 102, camera_id: 2, alert_type: 'line_crossing', severity: 'medium', offset_s: 12.0 },
        ]}
      />,
    )
    expect(screen.getByText(/intrusion \(high\)/i)).toBeInTheDocument()
    const slider = screen.getByLabelText('Incident replay timeline position')
    fireEvent.change(slider, { target: { value: '12' } })
    expect(screen.getByText(/line_crossing \(medium\)/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '2x' }))
    expect(screen.getByText(/Cursor 12\.0s \(2x\)/)).toBeInTheDocument()
  })

  it('advances cursor during playback and uses unique scrubber ids per instance', () => {
    vi.useFakeTimers()
    try {
      render(
        <>
          <IncidentReplayWall title="Wall A" cameraIds={[1]} durationS={1.5} events={[]} />
          <IncidentReplayWall title="Wall B" cameraIds={[2]} durationS={2} events={[]} />
        </>,
      )
      const sliders = screen.getAllByLabelText('Incident replay timeline position')
      expect(sliders).toHaveLength(2)
      expect(sliders[0].id).not.toBe(sliders[1].id)

      const playButtons = screen.getAllByRole('button', { name: 'Play' })
      fireEvent.click(screen.getAllByRole('button', { name: '2x' })[0])
      fireEvent.click(playButtons[0])
      act(() => {
        vi.advanceTimersByTime(1000)
      })
      expect(screen.getByText(/Cursor 1\.5s \(2x\)/)).toBeInTheDocument()
      expect(screen.getAllByRole('button', { name: 'Play' })).toHaveLength(2)
    } finally {
      vi.useRealTimers()
    }
  })
})
