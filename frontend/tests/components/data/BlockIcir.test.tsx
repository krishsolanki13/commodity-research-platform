/**
 * The five places that show the block ICIR share one label and one hint, and none gives the
 * number a colour of its own.
 */
import { render, screen } from '@testing-library/react'
import type { ReactElement } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { server } from '../../setup'
import { goldEmaEvalFixture } from '../../mocks/fixtures/signal-eval'
import { goldEmaRunDetailFixture, MOCK_RUN_ID } from '../../mocks/fixtures/run-detail'
import { ICGateStrip } from '@/components/data/ICGateStrip'
import { EvalSummaryCard } from '@/features/backtest/EvalSummaryCard'
import { WorkbenchEvidenceCanvas } from '@/features/research/WorkbenchEvidenceCanvas'
import { RunSignalQualityTab } from '@/features/runs/RunSignalQualityTab'
import { RunArtifactsTab } from '@/features/runs/RunArtifactsTab'
import type { components } from '@/api/schema'

type SignalEvaluateResponse = components['schemas']['SignalEvaluateResponse']

const HINT = 'Not evidence of skill. For a slow signal, noise alone gives values near -1.3.'

// A value and a band that would both be coloured
const EVALUATION = { ...goldEmaEvalFixture.evaluation, icir: 0.72, ic: 0.061 }
const STRONG = { ...EVALUATION, ic_band: 'strong' as const }

function canvas(evaluation: SignalEvaluateResponse) {
  const empty = { index: [], columns: {} }
  return (
    <WorkbenchEvidenceCanvas
      asset="gold"
      strategy={evaluation.strategy}
      params={evaluation.params}
      featureSpecs={[]}
      fromDate="2015-01-01"
      toDate="2026-07-15"
      lastEvaluatedConfigHash={null}
      evaluationResult={{
        features: {
          asset: 'gold',
          from_date: '2015-01-01',
          to_date: '2026-07-15',
          bars: 0,
          specs: [],
          columns: empty,
        },
        signal: {
          asset: 'gold',
          strategy: evaluation.strategy,
          params: evaluation.params,
          bars: 0,
          raw_signal: empty,
          position_signal: empty,
        },
        evaluation,
        evaluatedAt: '2026-07-15T00:00:00Z',
      }}
    />
  )
}

const PLACES: [string, ReactElement][] = [
  [
    'IC gate strip',
    <ICGateStrip
      key="gate"
      evaluation={STRONG}
      onConfigureBacktest={vi.fn()}
      onOverride={vi.fn()}
    />,
  ],
  [
    'evaluation card of the strategy builder',
    <EvalSummaryCard
      key="card"
      evaluation={STRONG}
      evalOverride={false}
      asset="gold"
      strategy="ema_crossover"
    />,
  ],
  ['evidence canvas', canvas({ ...goldEmaEvalFixture, evaluation: STRONG })],
  ['signal quality tab', <RunSignalQualityTab key="quality" runId={MOCK_RUN_ID} />],
  ['artifacts tab', <RunArtifactsTab key="artifacts" runId={MOCK_RUN_ID} />],
]

function open(element: ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>{element}</MemoryRouter>
    </QueryClientProvider>
  )
}

describe('block ICIR', () => {
  beforeEach(() => {
    server.use(
      http.get(`http://localhost:8000/api/runs/${MOCK_RUN_ID}`, () =>
        HttpResponse.json({ ...goldEmaRunDetailFixture, signal_evaluation: STRONG })
      )
    )
  })

  // Input: ICIR 0.72 in a strong band
  it.each(PLACES)('has the label, the hint and no colour: %s', async (_place, element) => {
    const { container } = open(element)
    expect(await screen.findByText('Block ICIR')).toBeInTheDocument()
    expect(screen.queryByText('ICIR')).not.toBeInTheDocument()
    expect(container.querySelector(`[data-hint="${HINT}"]`)).not.toBeNull()
    const value = screen.getByText(/0\.720/)
    expect(value.getAttribute('style') ?? '').not.toMatch(/--ic-|--text-gain|--text-loss/)
  })
})

describe('evidence canvas', () => {
  // Input: a spread evaluation with one period too short for the test
  it('shows the ADF test by period', async () => {
    open(
      canvas({
        ...goldEmaEvalFixture,
        strategy: 'wti_brent_spread',
        adf_table: [
          {
            label: 'full window',
            start: '2010-01-04',
            end: '2026-07-15',
            n_obs: 4100,
            tau: -3.41,
            p_value: 0.0106,
          },
          {
            label: '2025-2026',
            start: '2025-01-02',
            end: '2026-07-15',
            n_obs: 120,
            tau: null,
            p_value: null,
          },
        ],
      })
    )
    const table = await screen.findByRole('table', { name: 'ADF test by period' })
    expect(table).toHaveTextContent('full window')
    expect(table).toHaveTextContent('\u22123.41')
    expect(table).toHaveTextContent('0.011')
    expect(table).toHaveTextContent('too few days')
  })

  // Input: a carry evaluation over a window with gaps in the curve
  it('says on how many dates the curve was valid', () => {
    open(
      canvas({
        ...goldEmaEvalFixture,
        strategy: 'carry',
        carry_chain: { n_valid_dates: 180, n_dates: 420, first_valid_date: '2024-09-27' },
      })
    )
    expect(
      screen.getByText('Evaluated on 2015-01-02 to 2026-07-15; valid curve on 180 of 420 dates')
    ).toBeInTheDocument()
  })

  it('shows neither for other strategies', () => {
    open(canvas(goldEmaEvalFixture))
    expect(screen.queryByRole('table', { name: 'ADF test by period' })).not.toBeInTheDocument()
    expect(screen.queryByText(/valid curve on/)).not.toBeInTheDocument()
  })
})
