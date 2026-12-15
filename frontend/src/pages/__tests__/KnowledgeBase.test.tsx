import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import KnowledgeBase from '../KnowledgeBase';
import {
  articleSearchText,
  knowledgeArticles,
  knowledgeCategories,
} from '@/content/knowledgeBase';

const EARLY_WARNING_BANNED_WORDS =
  /\b(thinking|intent|intention|intentions|mind|violent|violence|threat|suspect|attack|assault|aggressive|aggression)\b/i;

function renderKnowledgeBase(entry = '/knowledge-base') {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <KnowledgeBase />
    </MemoryRouter>,
  );
}

describe('Knowledge Base', () => {
  it('covers every learning category with unique deep links and valid related references', () => {
    expect(knowledgeArticles.length).toBeGreaterThanOrEqual(38);
    const ids = new Set(knowledgeArticles.map((article) => article.id));
    expect(ids.size).toBe(knowledgeArticles.length);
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
      for (const relatedId of article.related ?? []) {
        expect(ids.has(relatedId)).toBe(true);
      }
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
      screen.getByText(/Not selectable or runtime-validated in Sentinel 3\.0/),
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

  it('includes Sentinel 3.0 guides for Camera Bridge, People, Early Warning, and Footage Integrity', () => {
    for (const id of [
      'live-view',
      'camera-wizard-and-bridge',
      'face-recognition',
      'early-warning',
      'footage-integrity',
    ]) {
      expect(knowledgeArticles.find((article) => article.id === id)).toBeDefined();
    }

    const earlyWarning = knowledgeArticles.find((a) => a.id === 'early-warning')!;
    const ewText = articleSearchText(earlyWarning);
    expect(EARLY_WARNING_BANNED_WORDS.test(ewText)).toBe(false);
    expect(ewText.includes('%')).toBe(false);
    expect(ewText.includes('weapon detected')).toBe(false);
    expect(ewText).toContain('event score (uncalibrated)');
    expect(ewText).toContain('person down — welfare check');
    expect(ewText).toContain('knife-like object near hand');
    expect(ewText).toContain('no action is taken against an individual on this alert alone');
  });
});
