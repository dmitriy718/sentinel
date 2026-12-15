/**
 * Copy lint for operator-facing AI Vision and Early Warning labels:
 * - No banned words from `sentinel/patterns/catalog.py` (`thinking`, `intent`,
 *   `mind`, `violent`, `violence`, `threat`, `suspect`, `attack`, `assault`,
 *   `aggressive`, `aggression`), no `"weapon detected"`, and no `"threat counts"`.
 * - Uncalibrated live scores are never shown as a percentage.
 */
import { describe, expect, it } from 'vitest'
import { render } from '@testing-library/react'
import { BAND_LABELS, LIVE_COPY, MODE_DESCRIPTIONS, MODE_LABELS, STAGE_LABELS, faceStatusText } from '../copy'
import {
  DEFAULT_SOPS,
  FEEDBACK_LABEL_OPTIONS,
  GENERAL_REASON_OPTIONS,
  PATTERN_CATALOG,
  SENSITIVITY_OPTIONS,
  SIGNAL_LABELS,
  SOP_FOOTER,
  STAGE_PRESENTATION,
  WEAPON_CLASS_OPTIONS,
  WELFARE_REASON_OPTIONS,
} from '@/lib/patterns'
import { monitorKnowledgeArticles } from '@/content/knowledgeMonitor'
import LiveHUD from '@/components/live/LiveHUD'
import PatternOverlayHUD from '@/components/live/PatternOverlayHUD'
import IdentityCard from '@/components/live/IdentityCard'
import TimelineRibbon from '@/components/live/TimelineRibbon'

const BANNED_WORDS =
  /\b(thinking|intent|intention|intentions|mind|violent|violence|threat|threats|suspect|suspects|attack|attacks|assault|assaults|aggressive|aggression)\b|weapon\s+detected/i

const LIVE_SOURCES = import.meta.glob(
  [
    '../../../components/live/*.{ts,tsx}',
    '../*.ts',
    '../../../components/InferenceTracePanel.tsx',
    '../../../pages/LiveView.tsx',
  ],
  { query: '?raw', import: 'default', eager: true },
) as Record<string, string>

const EARLY_WARNING_SOURCES = import.meta.glob(
  [
    '../../patterns.ts',
    '../../../components/patterns/*.{ts,tsx}',
    '../../../pages/EarlyWarning.tsx',
  ],
  { query: '?raw', import: 'default', eager: true },
) as Record<string, string>

const EXTENDED_PAGE_SOURCES = import.meta.glob(
  [
    '../../../pages/Settings.tsx',
    '../../../pages/NLSearch.tsx',
    '../../../pages/ROI.tsx',
  ],
  { query: '?raw', import: 'default', eager: true },
) as Record<string, string>

function strings(value: unknown): string[] {
  if (typeof value === 'string') return [value]
  if (Array.isArray(value)) return value.flatMap(strings)
  if (value && typeof value === 'object') return Object.values(value).flatMap(strings)
  return []
}

function lintLive(texts: string[]) {
  const problems: string[] = []
  for (const text of texts) {
    if (BANNED_WORDS.test(text)) problems.push(`banned word: ${text}`)
    if (text.includes('%')) problems.push(`percentage: ${text}`)
  }
  return problems
}

describe('AI Vision & Early Warning copy lint', () => {
  it('overlay labels and Early Warning catalog contain no banned words or uncalibrated percentages', () => {
    const texts = strings([
      LIVE_COPY,
      MODE_LABELS,
      MODE_DESCRIPTIONS,
      BAND_LABELS,
      STAGE_LABELS,
      PATTERN_CATALOG,
      STAGE_PRESENTATION,
      SIGNAL_LABELS,
      DEFAULT_SOPS,
      SOP_FOOTER,
      FEEDBACK_LABEL_OPTIONS,
      WELFARE_REASON_OPTIONS,
      GENERAL_REASON_OPTIONS,
      WEAPON_CLASS_OPTIONS,
      SENSITIVITY_OPTIONS,
    ])
    for (const status of ['matching', 'lowq', 'uncertain', 'known', 'new'] as const) {
      const text = faceStatusText(status)
      if (text) texts.push(text)
    }
    expect(lintLive(texts)).toEqual([])
    expect(PATTERN_CATALOG.weapon_near_hand.label).toBe('Knife-like object near hand')
  })

  it('the Live View knowledge-base article follows the same rules', () => {
    const article = monitorKnowledgeArticles.find((a) => a.id === 'live-view')
    expect(article).toBeDefined()
    expect(lintLive(strings(article))).toEqual([])
    expect(strings(article).join(' ')).toContain('Detector score (uncalibrated)')
  })

  it('rendered HUD, pattern meter, cards and timeline never show a score percentage or banned word', () => {
    const stats = {
      videoFps: 15,
      rxFps: 15,
      aiFps: 11.8,
      gpuMs: 6.1,
      gpuHistory: [6],
      tracked: 3,
      jitterMs: 90,
      facesKnown: 1,
      facesNew: 2,
    }
    const { container } = render(
      <div>
        <LiveHUD
          stats={stats}
          mode="analyst"
          allowedModes={['guard', 'analyst', 'cinematic']}
          onModeChange={() => undefined}
          toggles={{ boxes: true, trails: true, faces: true, patterns: true, zones: true, hud: true }}
          onToggle={() => undefined}
          reducedMotion={false}
          live
          stale={false}
        />
        <PatternOverlayHUD
          pattern={{
            sk: [],
            inactive: ['contact_impulse'],
            risk: 0.78,
            stage: 'welfare',
            sh: true,
          }}
        />
        <ul>
          <IdentityCard
            track={{
              id: 3,
              cls: 'person',
              dwell: 9,
              zones: ['Lobby'],
              identity: 'Known',
              identityNote: 'strong match · 2/3 agree',
              predicted: true,
            }}
            highlighted={false}
            showId
            onHover={() => undefined}
          />
        </ul>
        <TimelineRibbon buckets={[{ start: 100, people: 2 }]} ticks={[{ ts: 101, kind: 'alert' }]} now={200} showCounts />
      </div>,
    )
    const visible = [container.textContent ?? '']
    container.querySelectorAll('[title],[aria-label],[aria-valuetext]').forEach((el) => {
      visible.push(
        el.getAttribute('title') ?? '',
        el.getAttribute('aria-label') ?? '',
        el.getAttribute('aria-valuetext') ?? '',
      )
    })
    expect(lintLive(visible)).toEqual([])
  })

  it('live-view source files contain no banned operator words or percentage score templates', () => {
    const files = Object.entries(LIVE_SOURCES)
    expect(files.length).toBeGreaterThan(8)
    const problems: string[] = []
    for (const [file, source] of files) {
      const literals = source.match(/'[^'\n]*'|"[^"\n]*"|`[^`]*`|>[^<>{}\n]+</g) ?? []
      for (const literal of literals) {
        if (BANNED_WORDS.test(literal)) problems.push(`${file}: ${literal}`)
        if (/toFixed\([^)]*\)\s*}?\s*%|\*\s*100\)?\s*}?\s*%/.test(literal)) problems.push(`${file}: ${literal}`)
      }
    }
    expect(problems).toEqual([])
  })

  it('Early Warning frontend source files contain zero banned words or "weapon detected"', () => {
    const files = Object.entries(EARLY_WARNING_SOURCES)
    expect(files.length).toBeGreaterThanOrEqual(6)
    const problems: string[] = []
    for (const [file, source] of files) {
      const literals = source.match(/'[^'\n]*'|"[^"\n]*"|`[^`]*`|>[^<>{}\n]+</g) ?? []
      for (const literal of literals) {
        if (BANNED_WORDS.test(literal)) problems.push(`${file}: ${literal}`)
      }
    }
    expect(problems).toEqual([])
  })

  it('Settings, NLSearch, and ROI contain no banned words, CPU inference claims, employee productivity claims, or uncalibrated CLIP percentages', () => {
    const files = Object.entries(EXTENDED_PAGE_SOURCES)
    expect(files.length).toBe(3)
    const problems: string[] = []
    for (const [file, source] of files) {
      const literals = source.match(/'[^'\n]*'|"[^"\n]*"|`[^`]*`|>[^<>{}\n]+</g) ?? []
      for (const literal of literals) {
        if (BANNED_WORDS.test(literal)) problems.push(`${file}: ${literal}`)
        if (/CPU inference|Edge \/ CPU|employee productivity/i.test(literal)) {
          problems.push(`${file}: ${literal}`)
        }
      }
      if (file.endsWith('NLSearch.tsx')) {
        if (/similarity\s*\*\s*100/.test(source) || /%\s*match/i.test(source)) {
          problems.push(`${file}: uncalibrated similarity percentage`)
        }
        expect(source).toContain('(uncalibrated)')
      }
      if (file.endsWith('ROI.tsx')) {
        expect(source).toContain('What-if scenario assumptions (not guaranteed outcomes)')
        expect(source).toContain('1499')
      }
    }
    expect(problems).toEqual([])
  })
})
