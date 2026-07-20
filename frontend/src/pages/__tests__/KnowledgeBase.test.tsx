import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import KnowledgeBase from '../KnowledgeBase';
import {
  knowledgeArticles,
  knowledgeCategories,
} from '@/content/knowledgeBase';

function renderKnowledgeBase(entry = '/knowledge-base') {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <KnowledgeBase />
    </MemoryRouter>,
  );
}

describe('Knowledge Base', () => {
  it('covers every learning category with unique deep links', () => {
    expect(knowledgeArticles.length).toBeGreaterThanOrEqual(30);
    expect(new Set(knowledgeArticles.map((article) => article.id)).size).toBe(
      knowledgeArticles.length,
    );
    for (const category of knowledgeCategories) {
      expect(
        knowledgeArticles.some((article) => article.category === category.id),
      ).toBe(true);
    }
    for (const article of knowledgeArticles) {
      expect(article.sections.length).toBeGreaterThan(0);
      expect(new Set(article.sections.map((section) => section.id)).size).toBe(
        article.sections.length,
      );
    }
  });

  it('opens with premium overview content and visual guidance', () => {
    renderKnowledgeBase();

    expect(
      screen.getByRole('heading', { name: 'Knowledge Base', level: 1 }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: 'Sentinel at a Glance', level: 1 }),
    ).toBeInTheDocument();
    expect(screen.getByText('The operating path')).toBeInTheDocument();
    expect(
      screen.getByRole('textbox', { name: 'Search the Knowledge Base' }),
    ).toBeInTheDocument();
  });

  it('searches full article content and explains FP8 honestly', async () => {
    const user = userEvent.setup();
    renderKnowledgeBase();

    await user.type(
      screen.getByRole('textbox', { name: 'Search the Knowledge Base' }),
      'FP8',
    );
    await user.click(
      screen.getByRole('button', {
        name: /Precision Explained: FP32, FP16, FP8 & INT8/,
      }),
    );

    expect(
      screen.getByRole('heading', {
        name: 'Precision Explained: FP32, FP16, FP8 & INT8',
        level: 1,
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Not selectable or runtime-validated in Sentinel 2\.3/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Do not relabel INT8 as FP8/),
    ).toBeInTheDocument();
  });

  it('supports direct links to a specific article', () => {
    renderKnowledgeBase('/knowledge-base?article=camera-commissioning');

    expect(
      screen.getByRole('heading', {
        name: 'Cameras: Scan, Add & Commission',
        level: 1,
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', {
        name: 'Commissioning proves the whole path',
        level: 2,
      }),
    ).toBeInTheDocument();
  });
});
