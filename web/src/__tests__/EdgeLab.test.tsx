import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HelmetProvider } from 'react-helmet-async';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { EdgeLab } from '@/pages/EdgeLab';
import { Nav } from '@/components/layout/Nav';
import {
  resolveEdgeLabVariant,
  sanitizeRefSource,
  type EdgeLabVariantKey,
} from '@/data/edgelabVariants';
import { MarketingApiError } from '@/lib/marketing-api';

const postMarketingFormMock = vi.fn();

vi.mock('@/lib/marketing-api', async () => {
  const actual =
    await vi.importActual<typeof import('@/lib/marketing-api')>(
      '@/lib/marketing-api',
    );
  return {
    ...actual,
    postMarketingForm: (...args: unknown[]) => postMarketingFormMock(...args),
  };
});

function renderEdgeLab(
  initialEntry: string,
  defaultVariant: EdgeLabVariantKey = 'horizonsvc',
) {
  return render(
    <HelmetProvider>
      <MemoryRouter initialEntries={[initialEntry]}>
        <Nav />
        <Routes>
          <Route
            path="/edgelab"
            element={<EdgeLab defaultVariant={defaultVariant} />}
          />
          <Route
            path="/sentinel/edgelab"
            element={<EdgeLab defaultVariant="sentinel" />}
          />
        </Routes>
      </MemoryRouter>
    </HelmetProvider>,
  );
}

describe('EdgeLab variant resolution & attribution', () => {
  it('resolves explicit ?variant=, ?ref=, hostname, and fallback cleanly', () => {
    expect(resolveEdgeLabVariant('?variant=sentinel', 'horizonsvc.com')).toBe(
      'sentinel',
    );
    expect(resolveEdgeLabVariant('?ref=novahorizon', 'horizonsvc.com')).toBe(
      'novahorizon',
    );
    expect(resolveEdgeLabVariant('?ref=nodeandbench', 'horizonsvc.com')).toBe(
      'nodeandbench',
    );
    expect(resolveEdgeLabVariant('?ref=edgelab_sub', 'horizonsvc.com')).toBe(
      'horizonsvc',
    );
    expect(resolveEdgeLabVariant('', 'lab.nodeandbench.com')).toBe(
      'nodeandbench',
    );
    expect(resolveEdgeLabVariant('', 'unknown.example.com', 'sentinel')).toBe(
      'sentinel',
    );
    expect(resolveEdgeLabVariant('', 'horizonsvc.com')).toBe('horizonsvc');
  });

  it('sanitizes ?ref= attribution tags to safe <=64 char tokens', () => {
    expect(sanitizeRefSource('?ref=NodeAndBench!<>', 'horizonsvc')).toBe(
      'edgelab_nodeandbench',
    );
    expect(sanitizeRefSource('', 'sentinel')).toBe('edgelab_sentinel');
    expect(sanitizeRefSource('?ref=' + 'a'.repeat(100), 'horizonsvc').length).toBeLessThanOrEqual(
      64,
    );
  });
});

describe('EdgeLab SPA variants', () => {
  beforeEach(() => {
    postMarketingFormMock.mockReset();
    postMarketingFormMock.mockResolvedValue(undefined);
    Element.prototype.scrollIntoView = vi.fn();
  });

  it('renders Horizon Services commercial B2B variant by default', () => {
    const { container } = renderEdgeLab('/edgelab');
    expect(container.querySelector('[data-edgelab-theme="horizonsvc"]')).toBeInTheDocument();
    expect(
      screen.getByRole('heading', {
        level: 1,
        name: /Dedicated real-hardware CI runners for Edge AI/i,
      }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText('Isolated tenant VLAN diagram')).toBeInTheDocument();
    expect(screen.getByText('Jetson Orin Nano Super')).toBeInTheDocument();
    expect(screen.getByText('$299–$399')).toBeInTheDocument();
    expect(screen.getByText('Pi 5 (8 GB) + AI HAT+ 2')).toBeInTheDocument();
    expect(screen.getByText('Zero Live Cameras')).toBeInTheDocument();
    expect(
      screen.getByText(/Pilot Onboarding & Procurement Flow/i),
    ).toBeInTheDocument();
    expect(container.querySelector('[data-nav-theme="horizonsvc"]')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Horizon B2B/i })).toHaveAttribute('aria-current', 'page');
  });

  it('renders Sentinel dogfood variant on /sentinel/edgelab', () => {
    const { container } = renderEdgeLab('/sentinel/edgelab');
    expect(container.querySelector('[data-edgelab-theme="sentinel"]')).toBeInTheDocument();
    expect(
      screen.getByRole('heading', {
        level: 1,
        name: /How Sentinel 4.5 is tested on real edge silicon/i,
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByLabelText('Sentinel RTX 5060 real_model CI output'),
    ).toBeInTheDocument();
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(screen.getByText('CTRL-01')).toBeInTheDocument();
    expect(container.querySelector('[data-nav-theme="sentinel"]')).toBeInTheDocument();
    expect(
      screen.getByText(/Real bugs caught on real hardware before release/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('link', { name: /View Sentinel on GitHub/i }),
    ).toHaveAttribute('href', 'https://github.com/dmitriy718/sentinel');
  });

  it('renders NovaHorizon CapEx-avoidance variant via ?ref=novahorizon', () => {
    const { container } = renderEdgeLab('/edgelab?ref=novahorizon');
    expect(container.querySelector('[data-edgelab-theme="novahorizon"]')).toBeInTheDocument();
    expect(
      screen.getByRole('heading', {
        level: 1,
        name: /Skip peak hardware CapEx/i,
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByLabelText('Late-2026 CapEx versus EdgeLab pilot comparison'),
    ).toBeInTheDocument();
    expect(container.querySelector('[data-nav-theme="novahorizon"]')).toBeInTheDocument();
  });

  it('renders Node & Bench YouTube variant with 3-part roadmap & 2026 prices', () => {
    const { container } = renderEdgeLab('/edgelab?ref=nodeandbench');
    expect(container.querySelector('[data-edgelab-theme="nodeandbench"]')).toBeInTheDocument();
    expect(
      screen.getByRole('heading', {
        level: 1,
        name: /Real boards. Real watts. Zero cloud hand-waving./i,
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByLabelText('Node and Bench Episode 1 showdown card'),
    ).toBeInTheDocument();
    expect(screen.getByText(/3-Part Node & Bench Series Roadmap/i)).toBeInTheDocument();
    expect(
      screen.getByText(/Bench Notes & Real Hardware Gotchas/i),
    ).toBeInTheDocument();
    expect(container.querySelector('[data-nav-theme="nodeandbench"]')).toBeInTheDocument();
    expect(screen.getByText('$399–$500+ kit')).toBeInTheDocument();
  });

  it('validates consent, pre-selects SKU, and submits POST /api/contact with attribution', async () => {
    const user = userEvent.setup();
    renderEdgeLab('/edgelab?ref=nodeandbench&sku=rpi5-8gb-ai-hat2');

    const skuSelect = screen.getByLabelText(
      /Preferred hardware runner/i,
    ) as HTMLSelectElement;
    expect(skuSelect.value).toBe('rpi5-8gb-ai-hat2');

    await user.click(
      screen.getByRole('button', { name: /Request Pilot Slot/i }),
    );
    expect(
      await screen.findByText(
        /Please authorize us to follow up about your pilot request/i,
      ),
    ).toBeInTheDocument();

    await user.type(screen.getByLabelText('Full name'), 'Alex Rivera');
    await user.type(screen.getByLabelText('Work email'), 'alex@benchtest.dev');
    await user.type(
      screen.getByLabelText(/Organization \/ team/i),
      'Bench Robotics',
    );
    await user.type(
      screen.getByLabelText(/Workloads, frameworks/i),
      'Need Hailo-10H .hef benchmark CI on private repo with RTSP test clip.',
    );
    const consent = screen.getByRole('checkbox');
    await user.click(consent);
    expect(
      screen.queryByText(
        /Please authorize us to follow up about your pilot request/i,
      ),
    ).toBeNull();

    await user.click(
      screen.getByRole('button', { name: /Request Pilot Slot/i }),
    );

    await waitFor(() => {
      expect(postMarketingFormMock).toHaveBeenCalledTimes(1);
    });

    expect(postMarketingFormMock).toHaveBeenCalledWith(
      '/api/contact',
      expect.objectContaining({
        name: 'Alex Rivera',
        email: 'alex@benchtest.dev',
        organization: 'Bench Robotics',
        inquiry_type: 'edgelab_pilot',
        subject: 'EdgeLab CI Pilot — Pi 5 (8 GB) + AI HAT+ 2',
        source: 'edgelab_nodeandbench',
        consent_contact: 'yes',
      }),
    );
    expect(
      await screen.findByText('Pilot request received'),
    ).toBeInTheDocument();
  });

  it('displays formatted error alert when API submission fails', async () => {
    postMarketingFormMock.mockRejectedValueOnce(new MarketingApiError(503));
    const user = userEvent.setup();
    renderEdgeLab('/edgelab');

    await user.type(screen.getByLabelText('Full name'), 'Alex Rivera');
    await user.type(screen.getByLabelText('Work email'), 'alex@benchtest.dev');
    await user.type(
      screen.getByLabelText(/Organization \/ team/i),
      'Bench Robotics',
    );
    await user.type(
      screen.getByLabelText(/Workloads, frameworks/i),
      'Testing TensorRT engine build pipelines on Jetson Orin Nano Super.',
    );
    await user.click(screen.getByRole('checkbox'));
    await user.click(
      screen.getByRole('button', { name: /Request Pilot Slot/i }),
    );

    expect(await screen.findByRole('alert')).toHaveTextContent(
      /Unable to reach our servers/i,
    );
  });
});
