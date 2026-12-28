import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { describe, it, expect } from 'vitest'
import { server } from '../setup'
import { goldCurveSnapshotFixture } from '../mocks/fixtures/curve'
import { FuturesCurve } from '@/screens/intelligence/FuturesCurve'

// MSW handlers (curveHandlers) are registered globally in tests/setup.ts
// via the handlers/index.ts update from Increment 1.
// goldCurveSnapshotFixture has regime: 'contango', 4 points.

function renderScreen(path = '/intelligence') {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
    },
  })
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[path]}>
        <FuturesCurve />
      </MemoryRouter>
    </QueryClientProvider>
  )
}

describe('FuturesCurve screen (S9)', () => {
  it('renders EmptyState with asset selection prompt when no ?asset= in URL', async () => {
    renderScreen('/intelligence')

    await waitFor(() => {
      expect(screen.getByText(/select an asset to view the futures curve/i)).toBeTruthy()
    })
  })

  it('renders content sections when ?asset=gold is in URL', async () => {
    renderScreen('/intelligence?asset=gold&n_contracts=6&lookback=3Y')

    // Click "View Curve" to launch the results view
    const viewBtn = await waitFor(() => screen.getByText('View Curve'), { timeout: 3000 })
    fireEvent.click(viewBtn)

    // CurveKPIRow renders a Regime cell; check it eventually appears
    await waitFor(
      () => {
        expect(screen.getByText(/regime/i)).toBeTruthy()
      },
      { timeout: 5000 }
    )
  })

  it("shows 'CONTANGO' regime badge after snapshot loads for Gold", async () => {
    renderScreen('/intelligence?asset=gold&n_contracts=6&lookback=3Y')

    // Click "View Curve" to launch the results view
    const viewBtn = await waitFor(() => screen.getByText('View Curve'), { timeout: 3000 })
    fireEvent.click(viewBtn)

    await waitFor(
      () => {
        expect(screen.getByText('CONTANGO')).toBeTruthy()
      },
      { timeout: 5000 }
    )
  })

  it('renders screen without crash when a different asset is in URL', () => {
    // silver fixture returns same goldCurveSnapshotFixture shape from MSW
    expect(() => renderScreen('/intelligence?asset=silver')).not.toThrow()
  })

  it('renders CurveDateControl when asset is in URL', async () => {
    renderScreen('/intelligence?asset=gold&n_contracts=6&lookback=3Y')
    await waitFor(() => screen.getByText(/gold/i), { timeout: 5000 })
    expect(screen.queryByRole('button', { name: /use latest available date/i })).not.toBeNull()
  })

  // Input: the answer for a date whose front contract has no recent price
  it('explains a date without a valid curve and shows no numbers', async () => {
    server.use(
      http.get('http://localhost:8000/api/curves/gold/snapshot', () =>
        HttpResponse.json({
          ...goldCurveSnapshotFixture,
          observation_date: '2026-06-04',
          date: '2026-06-04',
          chain_status: 'no_valid_chain',
          reason: 'front_stale',
          first_valid_date: '2024-09-27',
          last_valid_date: '2026-07-15',
          regime: null,
          front_price: null,
          back_price: null,
          n_contracts: 0,
          annualized_slope_pct: null,
          roll_yield_annualized: null,
          basis: null,
          basis_pct: null,
          points: [],
        })
      )
    )
    renderScreen('/intelligence?asset=gold&observation_date=2026-06-04')
    fireEvent.click(await screen.findByText('View Curve'))

    expect(await screen.findByText('No valid curve on 2026-06-04')).toBeInTheDocument()
    expect(
      screen.getByText(
        'The front contract has no recent price. ' +
          'Valid curves lie between 2024-09-27 and 2026-07-15.'
      )
    ).toBeInTheDocument()
    expect(screen.queryByText('Front Price')).not.toBeInTheDocument()
    expect(screen.queryByText('Contract Inventory')).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.getByText('Term Structure History')).toBeInTheDocument()
  })

  it('says on how many dates of the history the curve was valid', async () => {
    renderScreen('/intelligence?asset=gold')
    fireEvent.click(await screen.findByText('View Curve'))
    expect(await screen.findByText(/valid curve on 10 of 10 dates/)).toBeInTheDocument()
  })
})
