import { render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import DataManagerScreen from '@/screens/system/DataManager'

function openDataManager(asset: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[`/system/data?asset=${asset}`]}>
        <DataManagerScreen />
      </MemoryRouter>
    </QueryClientProvider>
  )
}

const PROXY = 'proxy: US commercial crude stocks, same series as WTI'

describe('DataManager', () => {
  // Input: Brent with positioning reports; inventory coverage with proxy true
  it('Brent: shows both charts and says that the inventory series is a proxy', async () => {
    openDataManager('brent')
    expect(await screen.findByText('COT Net Speculative Positioning')).toBeInTheDocument()
    expect(await screen.findByText('EIA Inventory Surprise (z-score)')).toBeInTheDocument()
    expect(await screen.findByText(`Brent Crude ${PROXY}`)).toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/ICE London|excluded from CFTC/)
  })

  it('WTI: no proxy text beside the chart', async () => {
    openDataManager('wti')
    await screen.findByText('EIA Inventory Surprise (z-score)')
    await screen.findByRole('table', { name: 'EIA coverage' })
    expect(screen.queryByText(`WTI Crude ${PROXY}`)).not.toBeInTheDocument()
  })

  it('lists rows, report dates, the last effective date and the series', async () => {
    openDataManager('brent')
    const cot = await screen.findByRole('table', { name: 'COT coverage' })
    expect(within(cot).getByRole('row', { name: /Brent/ })).toHaveTextContent(
      'Brent Crude06765T7202012-01-032026-07-072026-07-13'
    )
    // Input: an asset without a file
    expect(within(cot).getByRole('row', { name: /Copper/ })).toHaveTextContent('no data')

    const eia = await screen.findByRole('table', { name: 'EIA coverage' })
    expect(within(eia).getByRole('row', { name: /Brent/ })).toHaveTextContent(PROXY)
    expect(within(eia).getByRole('row', { name: /WTI Crude/ })).not.toHaveTextContent(PROXY)
  })

  // Input: a verified share of 0.42 in both answers
  it('states the rule of the release dates and no verified share', async () => {
    openDataManager('brent')
    await screen.findByRole('table', { name: 'EIA coverage' })
    await screen.findByRole('table', { name: 'COT coverage' })
    expect(screen.getAllByText('Release dates follow a rule-based calendar.')).toHaveLength(2)
    expect(document.body.textContent).not.toMatch(/0\.42|42%|verified/)
  })
})
