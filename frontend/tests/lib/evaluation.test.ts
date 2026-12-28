import { describe, expect, it } from 'vitest'
import { evaluationFromLink, launchWindow } from '@/lib/evaluation'
import { sameParams } from '@/lib/params'
import { describeTargetVol } from '@/lib/sizing'
import { goldEmaEvalFixture } from '../mocks/fixtures/signal-eval'

const evaluation = goldEmaEvalFixture.evaluation

describe('evaluationFromLink', () => {
  it('reads a bare evaluation and the whole answer around one', () => {
    expect(evaluationFromLink(JSON.stringify(evaluation))?.ic).toBe(evaluation.ic)
    expect(evaluationFromLink(JSON.stringify(goldEmaEvalFixture))?.ic).toBe(evaluation.ic)
  })

  // Input: a link from before evaluations named their period
  it('treats an evaluation without a window as none', () => {
    // JSON leaves an undefined value out, as an old link does
    const old = { ...evaluation, window: undefined }
    expect(evaluationFromLink(JSON.stringify(old))).toBeNull()
    expect(evaluationFromLink(JSON.stringify({ ...evaluation, window: null }))).toBeNull()
  })

  it.each([null, '', 'not json', '3', 'null'])('returns null for %s', (raw) => {
    expect(evaluationFromLink(raw)).toBeNull()
  })

  // Input: the IC is null when a signal never moves; the evaluation still exists
  it('keeps an evaluation whose IC is null', () => {
    expect(evaluationFromLink(JSON.stringify({ ...evaluation, ic: null }))).not.toBeNull()
  })
})

describe('launch helpers', () => {
  it('takes the requested period, not the bars found in it', () => {
    expect(launchWindow(evaluationFromLink(JSON.stringify(evaluation)))).toEqual({
      from_date: '2015-01-01',
      to_date: '2026-07-15',
    })
    expect(launchWindow(null)).toBeNull()
  })

  it('compares parameters by name, not by order', () => {
    expect(sameParams({ a: 1, b: 2 }, { b: 2, a: 1 })).toBe(true)
    expect(sameParams({ a: 1, b: 2 }, { a: 1, b: 3 })).toBe(false)
    expect(sameParams({ a: 1 }, { a: 1, b: 2 })).toBe(false)
  })

  it('names the target volatility in words', () => {
    expect(describeTargetVol(0.01)).toBe('1% a year per asset')
    expect(describeTargetVol(0.0125)).toBe('1.25% a year per asset')
  })
})
