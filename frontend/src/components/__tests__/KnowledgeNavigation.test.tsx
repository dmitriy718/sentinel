import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import Sidebar from '../Sidebar';
import MobileNav from '../MobileNav';

describe('Knowledge Base navigation', () => {
  it('places the literal Knowledge Base link directly below Settings', async () => {
    render(
      <MemoryRouter>
        <Sidebar collapsed={false} onToggle={() => undefined} />
      </MemoryRouter>,
    );

    const settings = screen.getByRole('link', { name: 'Settings' });
    const knowledge = screen.getByRole('link', { name: 'Knowledge Base' });
    expect(
      settings.compareDocumentPosition(knowledge) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(knowledge).toHaveAttribute('href', '/knowledge-base');
  });

  it('keeps the Knowledge Base reachable on mobile via the More menu', async () => {
    const user = userEvent.setup();
    render(
      <MemoryRouter>
        <MobileNav />
      </MemoryRouter>,
    );

    await user.click(screen.getByRole('button', { name: 'More' }));
    expect(screen.getByRole('link', { name: 'Knowledge Base' })).toHaveAttribute(
      'href',
      '/knowledge-base',
    );
  });
});
