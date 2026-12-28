import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, it, expect } from 'vitest'
import { mockChartInstance, server } from '../../setup'
import { QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { queryClient } from '@/app/queryClient'
import { RegimeBreakdownChart } from '@/components/charts/RegimeBreakdownChart'
import { PortfolioRegimePanel } from '@/features/portfolio/PortfolioRegimePanel'
import type { components } from '@/api/schema'

type RegimeAttributionResponse = components['schemas']['RegimeAttributionResponse']

function Wrapper({ children }: { children: React.ReactNode }) {
  return (
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  )
}

function mockRegimeData(
  overrides: Partial<RegimeAttributionResponse> = {},
): RegimeAttributionResponse {
  return {
    run_id: '20260808_test_gold',
    asset: 'gold',
    strategy_name: 'ema_crossover',
    n_contracts: 4,
    computation_date: '2026-08-08',
    regime_metrics: {
      contango: {
        regime: 'contango',
        n_days: 100,
        coverage: 0.4,
        sharpe: 0.3,
        total_return: 0.12,
        max_drawdown: -0.05,
        n_trades: 10,
        win_rate: 0.5,
      },
      backwardation: {
        regime: 'backwardation',
        n_days: 80,
        coverage: 0.35,
        sharpe: 0.5,
        total_return: 0.18,
        max_drawdown: -0.04,
        n_trades: 8,
        win_rate: 0.55,
      },
      flat: {
        regime: 'flat',
        n_days: 50,
        coverage: 0.25,
        sharpe: 0.1,
        total_return: 0.04,
        max_drawdown: -0.02,
        n_trades: 5,
        win_rate: 0.4,
      },
    },
    regime_coverage: { contango: 0.4, backwardation: 0.35, flat: 0.25 },
    dominant_regime: 'contango',
    total_days_with_regime: 230,
    total_days_in_run: 250,
    git_sha: '0458306e',
    dirty_flag: false,
    package_versions: {},
    ...overrides,
  }
}

describe('RegimeBreakdownChart', () => {
  it('renders without crashing with mock regime metrics', () => {
    expect(() =>
      render(<RegimeBreakdownChart data={mockRegimeData()} />, { wrapper: Wrapper }),
    ).not.toThrow()
    expect(screen.getByText('Performance by Term Structure Regime')).toBeInTheDocument()
  })

  it('shows loading state when loading=true', () => {
    render(<RegimeBreakdownChart data={mockRegimeData()} loading={true} />, {
      wrapper: Wrapper,
    })
    expect(document.querySelector('.animate-shimmer')).toBeTruthy()
  })
})

describe('PortfolioRegimePanel', () => {
  it('shows empty state when assetRunIds is null', () => {
    render(<PortfolioRegimePanel runId="port-1" assetRunIds={null} />, {
      wrapper: Wrapper,
    })
    expect(screen.getByText('Regime attribution unavailable')).toBeInTheDocument()
  })

  it('shows empty state when assetRunIds is {}', () => {
    render(<PortfolioRegimePanel runId="port-1" assetRunIds={{}} />, {
      wrapper: Wrapper,
    })
    expect(screen.getByText('Regime attribution unavailable')).toBeInTheDocument()
  })
})

describe('regimes without a value', () => {
  beforeEach(() => {
    queryClient.clear()
    mockChartInstance.setOption.mockClear()
  })

  // Input: fewer than the needed days in one regime; before, it was drawn as a Sharpe of 0
  it('draws no bar for a regime without a Sharpe', () => {
    const data = mockRegimeData()
    data.regime_metrics.flat = {
      ...data.regime_metrics.flat,
      sharpe: null,
      total_return: null,
    }
    render(<RegimeBreakdownChart data={data} />, { wrapper: Wrapper })
    const option = mockChartInstance.setOption.mock.calls.at(-1)![0] as {
      series: { name: string; data: { value: number | null }[] }[]
    }
    const flat = option.series.find((s) => s.name === 'Flat')!
    expect(flat.data.map((d) => d.value)).toEqual([null, null])
  })

  // Input: no regime has enough days
  it('says so when there is nothing to draw', () => {
    render(<RegimeBreakdownChart data={mockRegimeData({ regime_metrics: {} })} />, {
      wrapper: Wrapper,
    })
    expect(
      screen.getByText('No regime has enough days with a valid futures curve.')
    ).toBeInTheDocument()
  })

  // Input: the dominant share of days has no curve, no asset has a day at all, or a new word
  it.each([
    ['insufficient', 'Portfolio Combined \u2014 Not enough curve data'],
    ['', 'Portfolio Combined \u2014 Not enough curve data'],
    ['steep', 'Portfolio Combined \u2014 Steep'],
  ])('names a dominant regime %j', async (dominant, text) => {
    const user = userEvent.setup()
    const api = 'http://localhost:8000/api/regime-attribution'
    server.use(
      http.post(`${api}/compute-portfolio`, () => HttpResponse.json({ job_id: 'job-1', status: 'queued' })),
      http.get(`${api}/job-1/status`, () =>
        HttpResponse.json({ job_id: 'job-1', status: 'complete' })
      ),
      http.get(`${api}/job-1/portfolio-result`, () =>
        HttpResponse.json({
          portfolio_run_id: 'port-1',
          n_assets_computed: 1,
          assets_computed: ['gold'],
          computation_date: '2026-08-08',
          portfolio_regime_metrics: mockRegimeData().regime_metrics,
          per_asset_metrics: {},
          dominant_regime: dominant,
          asset_weights: { gold: 1 },
        })
      )
    )
    render(<PortfolioRegimePanel runId="port-1" assetRunIds={{ gold: 'run-1' }} />, {
      wrapper: Wrapper,
    })
    await user.click(screen.getByRole('button', { name: 'Compute Regime Attribution' }))
    await waitFor(() => expect(screen.getByRole('option', { name: text })).toBeInTheDocument(), {
      timeout: 3000,
    })
  })
})
