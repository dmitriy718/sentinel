import { describe, expect, it } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { http, HttpResponse } from 'msw';
import { server } from '../../test/mocks/server';
import Search from '../Search';

describe('Smart Search filters', () => {
  it('sends object, camera, date, and confidence filters to the search API', async () => {
    const requests: URL[] = [];
    server.use(
      http.get('/api/search', ({ request }) => {
        requests.push(new URL(request.url));
        return HttpResponse.json([]);
      }),
    );
    const user = userEvent.setup();
    render(
      <MemoryRouter>
        <Search />
      </MemoryRouter>,
    );

    await user.selectOptions(await screen.findByLabelText('Object Type'), 'person');
    await user.selectOptions(screen.getByLabelText('Camera'), '1');
    await user.type(screen.getByLabelText('From'), '2026-07-01');
    await user.type(screen.getByLabelText('To'), '2026-07-20');
    await user.click(screen.getByRole('button', { name: /^Search$/ }));

    await waitFor(() => {
      const filtered = requests.find(
        (url) =>
          url.searchParams.get('alert_type') === 'person' &&
          url.searchParams.has('date_from') &&
          url.searchParams.has('date_to'),
      );
      expect(filtered).toBeDefined();
      expect(filtered?.searchParams.get('camera_id')).toBe('1');
      expect(filtered?.searchParams.get('min_confidence')).toBe('0.5');
      // Day boundaries are the user's local midnight / end of day, sent as UTC.
      expect(filtered?.searchParams.get('date_from')).toBe(new Date(2026, 6, 1, 0, 0, 0, 0).toISOString());
      expect(filtered?.searchParams.get('date_to')).toBe(new Date(2026, 6, 20, 23, 59, 59, 999).toISOString());
    });
  });
});
