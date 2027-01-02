import { describe, expect, it } from 'vitest'
import { runLabels } from '@/lib/run-label'

const ema = { run_id: '20261231_102351-8ab821_wti_ema', asset: 'wti', strategy: 'ema_crossover' }

describe('runLabels', () => {
  it('names a run by market and signal', () => {
    const gas = { run_id: '20261231_102400-11aa22_x', asset: 'natural_gas', strategy: 'carry' }
    expect([...runLabels([ema, gas]).values()]).toEqual([
      'WTI \u00b7 ema_crossover',
      'NATURAL_GAS \u00b7 carry',
    ])
  })

  // Input: two runs of the same market and signal. Before, both had the same name, and the chart
  // keyed by name drew one line for the two.
  it('gives two runs of the same signal different names', () => {
    const second = { ...ema, run_id: '20270101_090000-77cc01_wti_ema' }
    expect([...runLabels([ema, second]).values()]).toEqual([
      'WTI \u00b7 ema_crossover \u00b7 20261231_102351-8ab821',
      'WTI \u00b7 ema_crossover \u00b7 20270101_090000-77cc01',
    ])
  })
})
