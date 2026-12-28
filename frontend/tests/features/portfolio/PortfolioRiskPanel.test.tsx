import { render, screen } from '@testing-library/react'
import { beforeEach, describe, it, expect } from 'vitest'
import { QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { queryClient } from '@/app/queryClient'
import { ContributionToRiskChart } from '@/components/charts/ContributionToRiskChart'
import { PortfolioRiskPanel } from '@/features/portfolio/PortfolioRiskPanel'
import { mockChartInstance } from '../../setup'
import type { components } from '@/api/schema'

type RiskReportResponse = components['schemas']['RiskReportResponse']
type VarLevel = components['schemas']['VarBacktestLevelResponse']

function Wrapper({ children }: { children: React.ReactNode }) {
  return (
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  )
}

const mockContribution = {
  gold: 0.22,
  silver: 0.18,
  copper: 0.15,
  wti: 0.2,
  brent: 0.15,
  natural_gas: 0.1,
}

function varLevel(overrides: Partial<VarLevel> = {}): VarLevel {
  return {
    n: 2500,
    exceptions: 22,
    expected: 25,
    kupiec_lr: 1.07,
    kupiec_p: 0.3,
    christoffersen_lr: 0.6,
    christoffersen_p: 0.44,
    cc_lr: 1.67,
    cc_p: 0.43,
    ...overrides,
  }
}

function backtest(level99: Partial<VarLevel> = {}): RiskReportResponse['var_backtest'] {
  return {
    status: 'ok',
    window: 252,
    levels: {
      '95': varLevel({ exceptions: 120, expected: 125, kupiec_p: 0.64 }),
      '99': varLevel({ traffic_light: 'green', traffic_light_exceptions: 3, ...level99 }),
    },
  }
}

function baseRisk(overrides: Partial<RiskReportResponse> = {}): RiskReportResponse {
  return {
    run_id: 'test-run',
    portfolio_var_95: 31948,
    portfolio_var_99: 44490,
    portfolio_var_95_pct: 0.0053,
    portfolio_var_99_pct: 0.0074,
    portfolio_es_95: 38000,
    portfolio_es_99: 52000,
    asset_var_95: { gold: 8200, silver: 15400 },
    asset_var_99: { gold: 11300, silver: 21000 },
    avg_gross_notional_by_asset: { gold: 1_000_000 },
    avg_net_notional_by_asset: { gold: 500_000 },
    total_avg_gross_notional: 6_000_000,
    total_avg_net_notional: 1_200_000,
    portfolio_diversification_benefit: 1.42,
    lookback_days: 252,
    methodology: 'historical_simulation',
    asset_contribution_to_vol_usd: { gold: 10_000 },
    asset_contribution_to_vol_pct: mockContribution,
    as_of_date: '2026-07-15',
    n_obs: 252,
    portfolio_es_95_pct: 0.0063,
    portfolio_es_99_pct: 0.0087,
    avg_gross_notional_window: 600_000,
    portfolio_var_95_pct_gross: 0.0532,
    portfolio_var_99_pct_gross: 0.0742,
    portfolio_es_95_pct_gross: 0.0633,
    portfolio_es_99_pct_gross: 0.0867,
    var_backtest: backtest(),
    ...overrides,
  }
}

describe('ContributionToRiskChart', () => {
  it('renders without crashing given mock data', () => {
    expect(() =>
      render(<ContributionToRiskChart data={mockContribution} />, { wrapper: Wrapper })
    ).not.toThrow()
    expect(screen.getByText('Vol Contribution by Asset')).toBeInTheDocument()
  })

  it('renders loading state via ChartFrame', () => {
    render(<ContributionToRiskChart data={{}} loading={true} />, { wrapper: Wrapper })
    expect(document.querySelector('.animate-shimmer')).toBeTruthy()
  })
})

describe('ContributionToRiskChart with an offsetting asset', () => {
  beforeEach(() => mockChartInstance.setOption.mockClear())

  // Input: contributions 0.7, 0.4 and -0.1; an axis that starts at 0 hides the last one
  it('keeps the axis open below zero and puts the label on the outer side', () => {
    render(<ContributionToRiskChart data={{ gold: 0.7, wti: 0.4, brent: -0.1 }} />, {
      wrapper: Wrapper,
    })
    const option = mockChartInstance.setOption.mock.calls.at(-1)![0] as {
      xAxis: { min?: number }
      series: { data: { value: number; label: { position: string } }[] }[]
    }
    expect(option.xAxis.min).toBeUndefined()
    expect(option.series[0].data.map((d) => d.value)).toEqual([0.7, 0.4, -0.1])
    expect(option.series[0].data.map((d) => d.label.position)).toEqual(['right', 'right', 'left'])
  })
})

function renderRisk(overrides: Partial<RiskReportResponse> = {}) {
  render(<PortfolioRiskPanel risk={baseRisk(overrides)} />, { wrapper: Wrapper })
  // No result of a test may read as a proof
  expect(document.body.textContent).not.toMatch(/calibrated/i)
}

function rowOf(name: string): HTMLElement {
  return screen.getByRole('row', { name: new RegExp(`^${name}`) })
}

describe('PortfolioRiskPanel VaR backtest', () => {
  // Input: Kupiec p 0.30
  it('says not rejected for p 0.30', () => {
    renderRisk()
    expect(rowOf('99%')).toHaveTextContent('0.300 not rejected at 5%')
    expect(rowOf('99%')).toHaveTextContent('green (3 in 250 days)')
    expect(rowOf('95%')).toHaveTextContent('2500120125.0')
  })

  // Input: Kupiec p 0.014
  it('says rejected for p 0.014', () => {
    renderRisk({ var_backtest: backtest({ kupiec_p: 0.014 }) })
    expect(rowOf('99%')).toHaveTextContent('0.014 rejected at 5%')
    expect(rowOf('99%')).not.toHaveTextContent('0.014 not rejected')
  })

  // Input: p exactly at the limit
  it('does not reject at p 0.05', () => {
    renderRisk({ var_backtest: backtest({ kupiec_p: 0.05 }) })
    expect(rowOf('99%')).toHaveTextContent('0.050 not rejected at 5%')
  })

  // Input: status not_applicable
  it('gives the reason when there is no test', () => {
    const reason = '40 days have 252 days of P&L before them; 100 are needed'
    renderRisk({ var_backtest: { status: 'not_applicable', reason, window: 252, levels: {} } })
    expect(screen.getByText(`Not applicable: ${reason}`)).toBeInTheDocument()
    expect(screen.queryByRole('table', { name: 'VaR backtest' })).not.toBeInTheDocument()
  })

  // Input: a report from before these fields; the server fills them with null
  it('says not recorded for an old report, never zero', () => {
    renderRisk({
      as_of_date: null,
      n_obs: null,
      var_backtest: null,
      portfolio_es_95_pct: null,
      portfolio_es_99_pct: null,
      portfolio_var_95_pct_gross: null,
      portfolio_var_99_pct_gross: null,
      portfolio_es_95_pct_gross: null,
      portfolio_es_99_pct_gross: null,
      asset_contribution_to_vol_pct: {},
    })
    expect(screen.getByText(/^As of not recorded for this run/)).toBeInTheDocument()
    expect(rowOf('VaR 99%')).toHaveTextContent('$44.5k0.74%not recorded for this run')
    expect(rowOf('ES 95%')).toHaveTextContent('$38.0knot recorded for this run')
    expect(screen.getAllByText('not recorded for this run').length).toBeGreaterThan(2)
  })

  it('needs 250 tested days for the traffic light', () => {
    renderRisk({ var_backtest: backtest({ traffic_light: null, traffic_light_exceptions: null }) })
    expect(rowOf('99%')).toHaveTextContent('needs 250 tested days')
  })
})

describe('PortfolioRiskPanel measures', () => {
  it('states the date, the window and every measure in three units', () => {
    renderRisk()
    expect(screen.getByText('As of 2026-07-15, window 252 days (252 used)')).toBeInTheDocument()
    expect(rowOf('VaR 95%')).toHaveTextContent('$31.9k0.53%5.32%')
    expect(rowOf('ES 99%')).toHaveTextContent('$52.0k0.87%8.67%')
  })

  // Input: an asset without enough P&L is left out of two figures
  it('names the excluded assets', () => {
    renderRisk({ diversification_excluded: ['brent'], ctr_excluded: ['brent', 'natural_gas'] })
    expect(
      screen.getByText('Excluded from the diversification ratio: Brent Crude')
    ).toBeInTheDocument()
    expect(
      screen.getByText('Excluded from the contributions: Brent Crude, Natural Gas')
    ).toBeInTheDocument()
  })
})
