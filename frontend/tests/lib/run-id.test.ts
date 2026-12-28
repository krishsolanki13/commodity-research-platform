import { describe, expect, it } from 'vitest'
import { shortPortfolioName } from '@/lib/run-id'

describe('run identifiers', () => {
  // Input: the second form carries a random suffix; the old pattern left it unshortened
  it.each([
    '20260907_101500_portfolio_ema',
    '20261228_101500-a1b2c3_portfolio_ema',
    'poll_20260907_101500_portfolio_ema',
    'poll_20261228_101500-a1b2c3_portfolio_ema',
  ])('shortens %s to ema', (runId) => {
    expect(shortPortfolioName(runId)).toBe('ema')
  })
})
