import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'
import { mockChartInstance, server } from '../setup'
import { CurvePCA } from '@/screens/intelligence/CurvePCA'
import type { components } from '@/api/schema'

type CurvePCAResponse = components['schemas']['CurvePCAResponse']

const PCA_URL = 'http://localhost:8000/api/intelligence/pca'

const pca: CurvePCAResponse = {
  asset: 'gold',
  n_components: 3,
  n_contracts: 4,
  n_observation_dates: 49,
  computation_date: '2026-07-16',
  explained_variance_ratio: [0.93, 0.05, 0.01],
  cumulative_variance_ratio: [0.93, 0.98, 0.99],
  loadings: { PC1: [0.5, 0.5, 0.5, 0.5], PC2: [-0.6, -0.2, 0.2, 0.7], PC3: [0.4, -0.6, 0.5, -0.4] },
  factor_series: { PC1: [0.1, 0.2], PC2: [0.0, 0.1], PC3: [0.0, 0.0] },
  factor_index_epoch_ms: [1777593600000, 1777680000000],
  pc_labels: ['PC1', 'PC2', 'PC3'],
  factor_labels: ['level', 'slope', 'factor 3'],
  method: 'daily log changes, within contract',
  n_obs: 49,
  first_date: '2026-05-05',
  last_date: '2026-07-15',
}

async function runPca() {
  const user = userEvent.setup()
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/intelligence/pca?asset=gold']}>
        <CurvePCA />
      </MemoryRouter>
    </QueryClientProvider>
  )
  await user.click(await screen.findByRole('button', { name: 'View PCA' }))
}

describe('CurvePCA', () => {
  beforeEach(() => mockChartInstance.setOption.mockClear())

  // Input: labels level, slope and factor 3 on 49 days
  it('names the factors as the server does and states the sample', async () => {
    server.use(http.get(PCA_URL, () => HttpResponse.json(pca)))
    await runPca()
    expect(
      await screen.findByText(
        'PC1 level, PC2 slope, PC3 factor 3. PCA of daily log changes, within contract, ' +
          '49 days from 2026-05-05 to 2026-07-15'
      )
    ).toBeInTheDocument()

    const names = ['PC1 level', 'PC2 slope', 'PC3 factor 3']
    const options = mockChartInstance.setOption.mock.calls.map(
      ([option]) => option as { xAxis: { data?: string[] }; series: { name: string }[] }
    )
    expect(options.some((o) => o.xAxis.data?.join() === names.join())).toBe(true)
    expect(options.filter((o) => o.series.map((s) => s.name).join() === names.join())).toHaveLength(
      2
    )
  })

  // Input: a refusal other than missing coverage; before, the screen said "Computing" for ever
  it('shows why the server refused', async () => {
    const detail = 'Only 12 days have a close for 4 contracts; 30 are needed.'
    server.use(http.get(PCA_URL, () => HttpResponse.json({ detail }, { status: 422 })))
    await runPca()
    expect(await screen.findByRole('alert')).toHaveTextContent(detail)
    expect(screen.queryByText(/Computing PCA/)).not.toBeInTheDocument()
  })
})
