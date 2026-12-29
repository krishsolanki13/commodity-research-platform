import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { PortfolioLaunchPanel } from '@/features/portfolio/PortfolioLaunchPanel'

const RUN_ID = '20261228_101500-a1b2c3_portfolio_ema_crossover'

vi.mock('@/api/hooks', () => ({
  usePortfolioLaunch: () => ({
    mutateAsync: () => Promise.resolve({ run_id: 'poll_1' }),
    isPending: false,
  }),
  usePortfolioStatus: (id: string | null) => ({
    data: id ? { run_id: RUN_ID, status: 'complete' } : undefined,
  }),
}))

/** A parent like the screen: it renders again when told of a run, with a new function. */
function Parent({ calls }: { calls: string[] }) {
  const [, setCount] = useState(0)
  return (
    <PortfolioLaunchPanel
      strategy="ema_crossover"
      params={{ fast_period: 50, slow_period: 200 }}
      sizingMethod="fixed_notional"
      initialCapital={1_000_000}
      targetAnnualVol={0.01}
      onLaunched={(id) => {
        calls.push(id)
        // Bounded, so that a repeated call fails the test and does not hang it
        if (calls.length < 10) setCount(calls.length)
      }}
    />
  )
}

describe('PortfolioLaunchPanel onLaunched', () => {
  // Input: a parent that passes a new function on each render; before, each render called it
  // again until the page failed
  it('is called once for a finished launch', async () => {
    const calls: string[] = []
    render(<Parent calls={calls} />)
    await userEvent.click(screen.getByRole('button', { name: /launch portfolio backtest/i }))
    await waitFor(() => expect(calls.length).toBeGreaterThan(0))
    expect(calls).toEqual([RUN_ID])
  })
})
