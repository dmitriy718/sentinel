import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { server } from '../../test/mocks/server'
import { ZONE_COLORS, defaultZoneName } from '@/lib/patterns'
import type { ZoneShape } from '@/components/ZoneCanvas'

// Stub Konva ZoneCanvas in jsdom while matching its stateful zone list behavior
vi.mock('@/components/ZoneCanvas', () => ({
  default: function MockZoneCanvas({
    zoneType,
    zoneConfig,
    existingZones,
    onZonesChange,
  }: {
    zoneType: string
    zoneConfig?: Record<string, unknown> | null
    existingZones?: ZoneShape[]
    onZonesChange: (zones: ZoneShape[]) => void
  }) {
    const [shapes, setShapes] = useState<ZoneShape[] | null>(null)
    const current = shapes ?? existingZones ?? []
    return (
      <div data-testid="mock-zone-canvas" data-zone-type={zoneType}>
        <button
          type="button"
          onClick={() => {
            const next: ZoneShape[] = [
              ...current,
              {
                id: `drawn_${zoneType}`,
                name: defaultZoneName(zoneType),
                zone_type: zoneType,
                points: [
                  [0.1, 0.1],
                  [0.4, 0.1],
                  [0.4, 0.4],
                  [0.1, 0.4],
                ],
                color: ZONE_COLORS[zoneType] ?? '#94a3b8',
                config: zoneConfig ?? null,
              },
            ]
            setShapes(next)
            onZonesChange(next)
          }}
        >
          Draw mock zone
        </button>
      </div>
    )
  },
}))

import ZoneEditor from '../ZoneEditor'

describe('ZoneEditor Early Warning zone types', () => {
  it('supports drawing and saving pattern_exclusion and pattern_dwell zones with their configs', async () => {
    expect(ZONE_COLORS.pattern_exclusion).toBe('#14b8a6')
    expect(ZONE_COLORS.pattern_dwell).toBe('#a855f7')
    expect(defaultZoneName('pattern_exclusion')).toBe('Exclusion zone')
    expect(defaultZoneName('pattern_dwell')).toBe('Dwell zone')

    const createdZones: unknown[] = []
    let replacedZones: unknown[] = []

    server.use(
      http.get('/api/cameras/1/profiles', () =>
        HttpResponse.json([
          {
            id: 1,
            camera_id: 1,
            name: 'Daytime',
            template: 'restricted_area',
            is_active: true,
            config: null,
            zone_count: 1,
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
          },
        ]),
      ),
      http.get('/api/zones', () =>
        HttpResponse.json([
          {
            id: 5,
            camera_id: 1,
            profile_id: 1,
            name: 'Restricted lobby',
            zone_type: 'restricted',
            polygon: [
              [0.05, 0.05],
              [0.3, 0.05],
              [0.3, 0.3],
              [0.05, 0.3],
            ],
            config: null,
            is_enabled: true,
          },
        ]),
      ),
      http.put('/api/profiles/1/zones', async ({ request }) => {
        replacedZones = (await request.json()) as unknown[]
        return HttpResponse.json(replacedZones)
      }),
      http.post('/api/zones', async ({ request }) => {
        const body = await request.json()
        createdZones.push(body)
        return HttpResponse.json({ id: 90 + createdZones.length, ...(body as Record<string, unknown>) }, { status: 201 })
      }),
    )

    const user = userEvent.setup()
    render(
      <MemoryRouter initialEntries={['/cameras/1/profiles/1/edit']}>
        <Routes>
          <Route path="/cameras/:id/profiles/:profileId/edit" element={<ZoneEditor />} />
          <Route path="/cameras/:id/profiles" element={<div>Saved to profiles</div>} />
        </Routes>
      </MemoryRouter>,
    )

    const exclusionRadio = await screen.findByRole('radio', { name: /pattern_exclusion/i })
    const dwellRadio = screen.getByRole('radio', { name: /pattern_dwell/i })

    await user.click(exclusionRadio)
    expect(exclusionRadio).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByTestId('mock-zone-canvas')).toHaveAttribute('data-zone-type', 'pattern_exclusion')
    await user.click(screen.getByRole('button', { name: 'Draw mock zone' }))

    await user.click(dwellRadio)
    expect(dwellRadio).toHaveAttribute('aria-checked', 'true')
    const dwellInput = screen.getByLabelText(/Dwell threshold/i)
    await user.clear(dwellInput)
    await user.type(dwellInput, '600')
    await user.click(screen.getByRole('button', { name: 'Draw mock zone' }))

    await user.click(screen.getByRole('button', { name: /Save Zones/i }))
    await waitFor(() => expect(screen.getByText('Saved to profiles')).toBeInTheDocument())

    expect(replacedZones).toHaveLength(1)
    expect(createdZones).toHaveLength(2)
    expect(createdZones[0]).toMatchObject({
      profile_id: 1,
      zone_type: 'pattern_exclusion',
      name: 'Exclusion zone',
      config: { patterns: expect.arrayContaining(['person_down', 'weapon_near_hand']) },
    })
    expect(createdZones[1]).toMatchObject({
      profile_id: 1,
      zone_type: 'pattern_dwell',
      name: 'Dwell zone',
      config: { dwell_s: 600 },
    })
  })

  it('shows validation error when template zones drop below minZones and reports partial pattern recreate failures', async () => {
    server.use(
      http.get('/api/cameras/1/profiles', () =>
        HttpResponse.json([
          {
            id: 2,
            camera_id: 1,
            name: 'Lobby',
            template: 'restricted_area',
            is_active: true,
            config: null,
            zone_count: 1,
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
          },
        ]),
      ),
      http.get('/api/zones', () =>
        HttpResponse.json([
          {
            id: 10,
            camera_id: 1,
            profile_id: 2,
            name: 'Main lobby',
            zone_type: 'restricted',
            polygon: [
              [0.05, 0.05],
              [0.3, 0.05],
              [0.3, 0.3],
              [0.05, 0.3],
            ],
            config: null,
            is_enabled: true,
          },
        ]),
      ),
      http.put('/api/profiles/2/zones', async ({ request }) => HttpResponse.json(await request.json())),
      http.post('/api/zones', () => HttpResponse.json({ detail: 'Area limit exceeded' }, { status: 400 })),
    )

    const user = userEvent.setup()
    render(
      <MemoryRouter initialEntries={['/cameras/1/profiles/2/edit']}>
        <Routes>
          <Route path="/cameras/:id/profiles/:profileId/edit" element={<ZoneEditor />} />
          <Route path="/cameras/:id/profiles" element={<div>Saved to profiles</div>} />
        </Routes>
      </MemoryRouter>,
    )

    // Remove the sole template zone and verify Save reports validation error instead of silently dropping it
    const removeBtn = await screen.findByRole('button', { name: 'Remove Main lobby' })
    await user.click(removeBtn)
    await user.click(screen.getByRole('button', { name: /Save Zones/i }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/requires at least 1 zone/i)
    expect(screen.queryByText('Saved to profiles')).toBeNull()

    // Draw a replacement template zone AND a pattern_exclusion zone where POST /api/zones fails
    await user.click(screen.getByRole('button', { name: 'Draw mock zone' }))
    await user.click(screen.getByRole('radio', { name: /pattern_exclusion/i }))
    await user.click(screen.getByRole('button', { name: 'Draw mock zone' }))
    await user.click(screen.getByRole('button', { name: /Save Zones/i }))

    expect(await screen.findByRole('alert')).toHaveTextContent(/failed to recreate 1 Early Warning zone/i)
    expect(screen.queryByText('Saved to profiles')).toBeNull()
  })
})
