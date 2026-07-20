import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, act } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { CookieBanner } from '@/components/layout/CookieBanner';

// Mock analytics refresh
vi.mock('@/lib/analytics', () => ({
  refreshAnalytics: vi.fn(),
  analyticsWereLoaded: vi.fn(() => false),
}));

function renderBanner() {
  return render(
    <MemoryRouter>
      <CookieBanner />
    </MemoryRouter>,
  );
}

describe('CookieBanner', () => {
  beforeEach(() => {
    localStorage.clear();
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('shows after delay when no consent stored', async () => {
    renderBanner();
    expect(screen.queryByText('Cookie Preferences')).not.toBeInTheDocument();

    await act(async () => {
      vi.advanceTimersByTime(2000);
    });

    expect(screen.getByText('Cookie Preferences')).toBeInTheDocument();
  });

  it('does not show when consent is already stored', async () => {
    localStorage.setItem('sentinel-cookie-consent', JSON.stringify({
      essential: true,
      analytics: false,
      marketing: false,
    }));
    renderBanner();

    await act(async () => {
      vi.advanceTimersByTime(5000);
    });

    expect(screen.queryByText('Cookie Preferences')).not.toBeInTheDocument();
  });

  it('saves accept-all consent to localStorage', async () => {
    vi.useRealTimers(); // userEvent needs real timers
    localStorage.clear();

    // Directly set visible by using a shorter approach
    // We'll manipulate the timer, then switch to real timers for the click
    vi.useFakeTimers();
    renderBanner();
    await act(async () => {
      vi.advanceTimersByTime(2000);
    });
    vi.useRealTimers();

    const user = userEvent.setup();
    await user.click(screen.getByText('Accept All'));

    const stored = JSON.parse(localStorage.getItem('sentinel-cookie-consent')!);
    expect(stored).toEqual({ essential: true, analytics: true, marketing: true });
  });

  it('saves essential-only consent to localStorage', async () => {
    vi.useFakeTimers();
    renderBanner();
    await act(async () => {
      vi.advanceTimersByTime(2000);
    });
    vi.useRealTimers();

    const user = userEvent.setup();
    await user.click(screen.getByText('Essential Only'));

    const stored = JSON.parse(localStorage.getItem('sentinel-cookie-consent')!);
    expect(stored).toEqual({ essential: true, analytics: false, marketing: false });
  });
});
