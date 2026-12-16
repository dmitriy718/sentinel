import React, { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Navigate, Route, Routes } from 'react-router-dom';
import { http, HttpResponse } from 'msw';
import { server } from '../../test/mocks/server';
import { ToastProvider } from '@/components/Toast';
import { purgeLegacyLocalStorageTokens } from '@/lib/api';
import Layout from '@/components/Layout';
import Sidebar from '@/components/Sidebar';
import ProvenanceSealBadge from '@/components/live/ProvenanceSealBadge';
import SetupWizard from '../SetupWizard';
import People from '../People';
import NLSearch from '../NLSearch';
import ZoneEditor from '../ZoneEditor';
import Settings from '../Settings';

// Mock react-konva with accessible DOM elements so ZoneCanvas keyboard & prop sync
// behavior can be verified in jsdom without native canvas bindings.
vi.mock('react-konva', () => ({
  Stage: ({ children }: { children?: React.ReactNode }) => (
    <div data-testid="konva-stage">{children}</div>
  ),
  Layer: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
  Group: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
  Line: ({
    onClick,
  }: {
    onClick?: (e: { cancelBubble: boolean }) => void;
  }) => (
    <button
      type="button"
      data-testid="konva-zone-line"
      onClick={() => onClick?.({ cancelBubble: false })}
    />
  ),
  Circle: () => null,
  Text: ({ text }: { text?: string }) => <span>{text}</span>,
}));

import ZoneCanvas, { type ZoneShape } from '@/components/ZoneCanvas';

describe('Phoenix Drill #1 Frontend Remediations', () => {
  it('FE-01: dismissing SetupWizard sets sentinel-setup-dismissed and never traps the operator in a /setup redirect loop', async () => {
    sessionStorage.removeItem('sentinel-setup-dismissed');
    server.use(
      http.get('/api/onboarding/status', () =>
        HttpResponse.json({
          is_completed: false,
          current_step: 1,
          completed_steps: [],
          step_data: {},
        }),
      ),
      http.get('/api/cameras', () => HttpResponse.json([])),
    );

    const user = userEvent.setup();
    render(
      <ToastProvider>
        <MemoryRouter initialEntries={['/']}>
          <Routes>
            <Route element={<Layout />}>
              <Route path="/" element={<div data-testid="home-screen">Dashboard Home</div>} />
              <Route path="/setup" element={<SetupWizard />} />
            </Route>
          </Routes>
        </MemoryRouter>
      </ToastProvider>,
    );

    // First-run owner with 0 cameras is routed to SetupWizard
    expect(await screen.findByText('Welcome to Sentinel')).toBeInTheDocument();

    // Clicking "Set up later" must dismiss setup and stay on "/" without looping back to /setup
    await user.click(screen.getByRole('button', { name: 'Set up later' }));
    expect(await screen.findByTestId('home-screen')).toBeInTheDocument();
    expect(sessionStorage.getItem('sentinel-setup-dismissed')).toBe('1');
    expect(screen.queryByText('Welcome to Sentinel')).toBeNull();
  });

  it('FE-18: SetupWizard plugged-in empty scan offers "Use Camera Bridge instead"', async () => {
    server.use(http.get('/api/cameras/detect', () => HttpResponse.json([])));
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <MemoryRouter>
          <SetupWizard />
        </MemoryRouter>
      </ToastProvider>,
    );

    await user.click(screen.getByRole('button', { name: 'Get started' }));
    await user.click(screen.getByRole('button', { name: /Plugged into this Sentinel device/i }));
    const bridgeBtn = await screen.findByRole('button', { name: 'Use Camera Bridge instead' });
    await user.click(bridgeBtn);
    expect(await screen.findByText(/Download camera_bridge\.py/i)).toBeInTheDocument();
  });

  it('FE-02: ZoneCanvas ignores Backspace/Delete inside inputs and clears cleanly when existingZones becomes []', async () => {
    const initialZones: ZoneShape[] = [
      {
        id: 'z1',
        name: 'Lobby zone',
        zone_type: 'restricted',
        points: [
          [0.1, 0.1],
          [0.5, 0.1],
          [0.5, 0.5],
          [0.1, 0.5],
        ],
        color: '#ef4444',
      },
    ];

    function Harness() {
      const [zones, setZones] = useState<ZoneShape[]>(initialZones);
      return (
        <div>
          <input aria-label="Rename zone" defaultValue="Lobby zone" />
          <button type="button" onClick={() => setZones([])}>
            Clear all from sidebar
          </button>
          <ZoneCanvas
            streamUrl=""
            drawingTool="rectangle"
            existingZones={zones}
            zoneType="restricted"
            onZonesChange={setZones}
          />
        </div>
      );
    }

    const user = userEvent.setup();
    render(<Harness />);

    expect(screen.getByText('Lobby zone')).toBeInTheDocument();

    // Select the zone on the canvas
    await user.click(screen.getByTestId('konva-zone-line'));

    // Pressing Backspace or Delete inside an INPUT must NOT delete the selected zone
    const input = screen.getByLabelText('Rename zone');
    input.focus();
    fireEvent.keyDown(input, { key: 'Backspace', bubbles: true });
    fireEvent.keyDown(input, { key: 'Delete', bubbles: true });
    expect(screen.getByText('Lobby zone')).toBeInTheDocument();

    // Clearing existingZones to [] from the sidebar must empty ZoneCanvas
    await user.click(screen.getByRole('button', { name: 'Clear all from sidebar' }));
    await waitFor(() => expect(screen.queryByText('Lobby zone')).toBeNull());
  });

  it('FE-08: supports /people, redirects /faces to /people, and always shows People in Sidebar', async () => {
    server.use(
      http.get('/api/system/capabilities', () =>
        HttpResponse.json({
          architecture: 'amd64',
          model: 'yolov8s',
          precision: 'fp16',
          model_ready: true,
          capabilities: [
            { key: 'face_recognition', available: true, ready: false, label: 'People', reason: 'Onboarding needed' },
          ],
          profile_templates: [],
        }),
      ),
    );

    render(
      <MemoryRouter initialEntries={['/faces']}>
        <Sidebar collapsed={false} onToggle={() => undefined} />
        <Routes>
          <Route path="/people" element={<People />} />
          <Route path="/faces" element={<Navigate to="/people" replace />} />
        </Routes>
      </MemoryRouter>,
    );

    // /faces redirected to /people and rendered People heading
    expect(await screen.findByRole('heading', { name: /People/i })).toBeInTheDocument();
    // Sidebar shows link to /people even though face_recognition ready === false
    const peopleLink = screen.getByRole('link', { name: 'People' });
    expect(peopleLink).toHaveAttribute('href', '/people');
  });

  it('Drill-2 P1-6: ProvenanceSealBadge labels software forward-ratchet vs TPM 2.0 honestly', () => {
    const { rerender } = render(
      <ProvenanceSealBadge
        provenance={{ epochId: 3, verified: true, backendType: 'software_forward_ratchet', tpmPresent: false, lossless: false }}
      />,
    );
    expect(screen.getByText('Forward-ratchet epoch #3')).toBeInTheDocument();
    expect(screen.getByText('Clip receipt')).toBeInTheDocument();

    rerender(
      <ProvenanceSealBadge
        provenance={{ epochId: 4, verified: true, backendType: 'tpm2', tpmPresent: true, lossless: true }}
      />,
    );
    expect(screen.getByText('TPM 2.0 RoT epoch #4')).toBeInTheDocument();
    expect(screen.getByText('SEI lossless')).toBeInTheDocument();
  });

  it('Drill-2 P1-5: NLSearch renders zero-result empty state cleanly', async () => {
    server.use(
      http.get('/api/cameras', () => HttpResponse.json([{ id: 1, name: 'Lobby' }])),
      http.get('/api/nl-search', () =>
        HttpResponse.json({
          query: 'delivery truck',
          results: [],
          total_frames_searched: 120,
          clip_available: true,
        }),
      ),
    );
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <MemoryRouter>
          <NLSearch />
        </MemoryRouter>
      </ToastProvider>,
    );
    await user.type(screen.getByPlaceholderText("Describe what you're looking for..."), 'delivery truck');
    await user.click(screen.getByRole('button', { name: 'Search' }));
    expect(await screen.findByText('No matching frames found')).toBeInTheDocument();
  });

  it('Drill-2 P1-3 & P1-4: ZoneEditor opens queue_monitor template and Settings clears legacy tokens + renders Team & User Accounts', async () => {
    server.use(
      http.get('/api/cameras/1/profiles', () =>
        HttpResponse.json([
          {
            id: 11,
            camera_id: 1,
            name: 'Checkout Queue',
            template: 'queue_monitor',
            is_active: true,
            is_default: false,
            config: {},
            zones: [],
          },
        ]),
      ),
      http.get('/api/zones', () => HttpResponse.json([])),
      http.get('/api/profile-templates', () =>
        HttpResponse.json([
          {
            id: 'queue_monitor',
            name: 'Queue Monitor',
            description: 'Measure checkout wait times',
            zone_type: 'checkout',
            zone_label: 'Queue Area',
            detection_classes: ['person'],
            color: '#8b5cf6',
            max_zones: 4,
            min_zones: 1,
            default_config: {},
          },
        ]),
      ),
      http.get('/api/auth/me', () =>
        HttpResponse.json({
          id: 1,
          email: 'owner@sentinel.local',
          role: 'owner',
          is_platform_admin: false,
          tenant_id: 1,
          must_change_password: false,
        }),
      ),
      http.get('/api/admin/users', () =>
        HttpResponse.json([
          {
            id: 1,
            email: 'owner@sentinel.local',
            role: 'owner',
            is_platform_admin: false,
            is_active: true,
            tenant_id: 1,
          },
        ]),
      ),
    );

    render(
      <ToastProvider>
        <MemoryRouter initialEntries={['/cameras/1/profiles/11/edit']}>
          <Routes>
            <Route path="/cameras/:id/profiles/:profileId/edit" element={<ZoneEditor />} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>,
    );
    expect(await screen.findByText(/Checkout Queue/)).toBeInTheDocument();

    localStorage.setItem('token', 'legacy-leak');
    purgeLegacyLocalStorageTokens();
    expect(localStorage.getItem('token')).toBeNull();

    const user = userEvent.setup();
    render(
      <ToastProvider>
        <MemoryRouter initialEntries={['/settings']}>
          <Settings />
        </MemoryRouter>
      </ToastProvider>,
    );
    const accountTab = await screen.findByRole('tab', { name: /Account/i });
    await user.click(accountTab);
    expect(await screen.findByText(/Team & User Accounts/i)).toBeInTheDocument();
  });
});
