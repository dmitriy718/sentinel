import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { Input, SelectField } from '@/components/ui/Input';
import { DemoForm } from '@/components/forms/DemoForm';

const postMarketingFormMock = vi.fn();

vi.mock('@/lib/marketing-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/marketing-api')>('@/lib/marketing-api');
  return {
    ...actual,
    postMarketingForm: (...args: unknown[]) => postMarketingFormMock(...args),
  };
});

describe('Phoenix Drill #1 Marketing App Fixes', () => {
  beforeEach(() => {
    postMarketingFormMock.mockReset();
    postMarketingFormMock.mockResolvedValue(undefined);
  });

  it('WEB-01: Input and SelectField render error messages and link aria-describedby even when id is omitted', () => {
    render(
      <div>
        <Input label="Work Email" placeholder="name@company.com" error="Please enter a valid email address" />
        <SelectField
          label="Cameras"
          error="Please select camera count"
          options={[
            { value: '', label: 'Select cameras' },
            { value: '1-2', label: '1-2 cameras' },
          ]}
        />
      </div>,
    );

    const emailInput = screen.getByLabelText('Work Email');
    expect(emailInput).toHaveAttribute('aria-invalid', 'true');
    const emailError = screen.getByText('Please enter a valid email address');
    expect(emailError).toHaveAttribute('role', 'alert');
    expect(emailInput).toHaveAttribute('aria-describedby', emailError.id);

    const cameraSelect = screen.getByLabelText('Cameras');
    expect(cameraSelect).toHaveAttribute('aria-invalid', 'true');
    const selectError = screen.getByText('Please select camera count');
    expect(selectError).toHaveAttribute('role', 'alert');
    expect(cameraSelect).toHaveAttribute('aria-describedby', selectError.id);
  });

  it('WEB-10: DemoForm pre-selects tier from ?plan= query param and passes plan in submitted payload', async () => {
    const user = userEvent.setup();

    render(
      <MemoryRouter initialEntries={['/demo?plan=standard']}>
        <Routes>
          <Route path="/demo" element={<DemoForm />} />
        </Routes>
      </MemoryRouter>,
    );

    const planSelect = screen.getByLabelText('Preferred plan') as HTMLSelectElement;
    expect(planSelect.value).toBe('standard');

    await user.type(screen.getByLabelText('Full name'), 'Jane Smith');
    await user.type(screen.getByLabelText('Business name'), 'Horizon Retail');
    await user.type(screen.getByLabelText('Email address'), 'jane@example.com');

    await user.click(screen.getByRole('button', { name: /Book My Free Demo/i }));

    await waitFor(() => {
      expect(postMarketingFormMock).toHaveBeenCalledTimes(1);
    });

    expect(postMarketingFormMock).toHaveBeenCalledWith(
      '/api/demo-requests',
      expect.objectContaining({
        name: 'Jane Smith',
        business: 'Horizon Retail',
        email: 'jane@example.com',
        plan: 'standard',
        cameras: '1-2',
      }),
    );
  });
});
