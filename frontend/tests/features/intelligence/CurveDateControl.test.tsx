import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { describe, it, expect } from 'vitest'
import type { ReactNode } from 'react'
import { CurveDateControl } from '@/features/intelligence/CurveDateControl'

function makeWrapper(url: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={[url]}>{children}</MemoryRouter>
      </QueryClientProvider>
    )
  }
}

describe('CurveDateControl', () => {
  it('renders date control with Latest button when asset is in URL', async () => {
    render(<CurveDateControl />, {
      wrapper: makeWrapper('/intelligence?asset=gold'),
    })
    // findByRole is async — retries until found or timeout
    await expect(
      screen.findByRole('button', { name: /use latest available date/i }, { timeout: 5000 })
    ).resolves.toBeInTheDocument()
  })

  it('renders nothing when no asset is selected', () => {
    render(<CurveDateControl />, {
      wrapper: makeWrapper('/intelligence'),
    })
    expect(
      screen.queryByRole('button', { name: /use latest available date/i })
    ).not.toBeInTheDocument()
  })

  // Input: valid dates 29 May, 3 and 5 June of 4 trading days; a link with 4 June
  it('offers the valid dates, counts them and refuses a date between them', async () => {
    render(<CurveDateControl />, {
      wrapper: makeWrapper('/intelligence?asset=gold&observation_date=2026-06-04'),
    })
    expect(await screen.findByRole('option', { name: '2026-06-03' })).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: '2026-06-04' })).not.toBeInTheDocument()
    expect(screen.getByText('valid curve on 3 of 4 dates')).toBeInTheDocument()
    expect(screen.getByText(/2026-06-04 has no valid curve/)).toBeInTheDocument()
  })
})
