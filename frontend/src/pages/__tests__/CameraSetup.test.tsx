import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import CameraSetup from '../CameraSetup'

function renderCameraSetup() {
  return render(
    <MemoryRouter initialEntries={['/cameras/1/setup']}>
      <Routes>
        <Route path="/cameras/:id/setup" element={<CameraSetup />} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('Camera setup capability catalog', () => {
  it('keeps unavailable profiles visible and disabled with a truthful reason', async () => {
    renderCameraSetup()

    const ready = await screen.findByRole('button', { name: /Restricted Area/i })
    const unavailable = screen.getByRole('button', { name: /Weapons Scan/i })

    expect(ready).toBeEnabled()
    expect(unavailable).toBeDisabled()
    expect(screen.getByText('Module required')).toBeInTheDocument()
    expect(
      screen.getByText(/Provision an approved specialist weapon model/),
    ).toBeInTheDocument()
  })
})
