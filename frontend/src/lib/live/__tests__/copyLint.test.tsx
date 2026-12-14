/**
 * Copy lint for operator-facing AI Vision labels (panel binding change):
 * no "thinking", "intent" or "mind", and scores are never shown as a
 * percentage.
 */
import { describe, expect, it } from 'vitest'
import { render } from '@testing-library/react'
import { BAND_LABELS, LIVE_COPY, MODE_DESCRIPTIONS, MODE_LABELS, STAGE_LABELS, faceStatusText } from '../copy'
import { monitorKnowledgeArticles } from '@/content/knowledgeMonitor'
import LiveHUD from '@/components/live/LiveHUD'
import IdentityCard from '@/components/live/IdentityCard'
import TimelineRibbon from '@/components/live/TimelineRibbon'

const BANNED_WORDS = /\b(thinking|intent|intention|intentions|mind)\b/i
const SOURCES = import.meta.glob(
  ['../../../components/live/*.{ts,tsx}', '../*.ts', '../../../components/InferenceTracePanel.tsx', '../../../pages/LiveView.tsx'],
  { query: '?raw', import: 'default', eager: true },
) as Record<string, string>

function strings(value: unknown): string[] {
  if (typeof value === 'string') return [value]
  if (Array.isArray(value)) return value.flatMap(strings)
  if (value && typeof value === 'object') return Object.values(value).flatMap(strings)
  return []
}

function lint(texts: string[]) {
  const problems: string[] = []
  for (const text of texts) {
    if (BANNED_WORDS.test(text)) problems.push(`banned word: ${text}`)
    if (text.includes('%')) problems.push(`percentage: ${text}`)
  }
  return problems
}

describe('AI Vision copy lint', () => {
  it('overlay labels contain no banned words or percentages', () => {
    const texts = strings([LIVE_COPY, MODE_LABELS, MODE_DESCRIPTIONS, BAND_LABELS, STAGE_LABELS])
    for (const status of ['matching', 'lowq', 'uncertain', 'known', 'new'] as const) {
      const text = faceStatusText(status)
      if (text) texts.push(text)
    }
    expect(lint(texts)).toEqual([])
  })

  it('the Live View knowledge-base article follows the same rules', () => {
    const article = monitorKnowledgeArticles.find((a) => a.id === 'live-view')
    expect(article).toBeDefined()
    expect(lint(strings(article))).toEqual([])
    expect(strings(article).join(' ')).toContain('Detector score (uncalibrated)')
  })

  it('rendered HUD, cards and timeline never show a score percentage', () => {
    const stats = { videoFps: 15, rxFps: 15, aiFps: 11.8, gpuMs: 6.1, gpuHistory: [6], tracked: 3, jitterMs: 90, facesKnown: 1, facesNew: 2 }
    const { container } = render(
      <div>
        <LiveHUD stats={stats} mode="analyst" allowedModes={['guard', 'analyst', 'cinematic']} onModeChange={() => undefined}
          toggles={{ boxes: true, trails: true, faces: true, zones: true, hud: true }} onToggle={() => undefined}
          reducedMotion={false} live stale={false} />
        <ul>
          <IdentityCard track={{ id: 3, cls: 'person', dwell: 9, zones: ['Lobby'], identity: 'Known', identityNote: 'strong match · 2/3 agree', predicted: true }}
            highlighted={false} showId onHover={() => undefined} />
        </ul>
        <TimelineRibbon buckets={[{ start: 100, people: 2 }]} ticks={[{ ts: 101, kind: 'alert' }]} now={200} showCounts />
      </div>,
    )
    const visible = [container.textContent ?? '']
    container.querySelectorAll('[title],[aria-label]').forEach((el) => {
      visible.push(el.getAttribute('title') ?? '', el.getAttribute('aria-label') ?? '')
    })
    expect(lint(visible)).toEqual([])
  })

  it('live-view source files contain no banned operator words', () => {
    const files = Object.entries(SOURCES)
    expect(files.length).toBeGreaterThan(8)
    const problems: string[] = []
    for (const [file, source] of files) {
      // String literals and JSX text only (comments may discuss the rule itself).
      const literals = source.match(/'[^'\n]*'|"[^"\n]*"|`[^`]*`|>[^<>{}\n]+</g) ?? []
      for (const literal of literals) {
        if (BANNED_WORDS.test(literal)) problems.push(`${file}: ${literal}`)
        if (/toFixed\([^)]*\)\s*}?\s*%|\*\s*100\)?\s*}?\s*%/.test(literal)) problems.push(`${file}: ${literal}`)
      }
    }
    expect(problems).toEqual([])
  })
})
