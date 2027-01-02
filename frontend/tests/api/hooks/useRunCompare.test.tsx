import { describe, it, expect } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import React from 'react'
import { useRunCompare } from '@/api/hooks/useRunCompare'
import { http, HttpResponse } from 'msw'
import { compareFixture } from '../../mocks/fixtures/compare'
import { server } from '../../setup'

function makeWrapper() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return (
      <QueryClientProvider client={qc}>
        <MemoryRouter>{children}</MemoryRouter>
      </QueryClientProvider>
    )
  }
}

describe('useRunCompare', () => {
  it('returns CompareResponse with 2 runs and aligned_series', async () => {
    const { result } = renderHook(() => useRunCompare(['run-a', 'run-b']), {
      wrapper: makeWrapper(),
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data?.runs).toHaveLength(2)
    expect(result.current.data?.aligned_series).toHaveLength(2)
  })

  // Input: the run that stands first has the larger id. Before, the ids were sorted, so the
  // differences were to the other run.
  it('asks for the runs in the order of the address', async () => {
    const asked: unknown[] = []
    server.use(
      http.post('http://localhost:8000/api/runs/compare', async ({ request }) => {
        asked.push(await request.json())
        return HttpResponse.json(compareFixture)
      })
    )
    const { result } = renderHook(() => useRunCompare(['run-b', 'run-a']), {
      wrapper: makeWrapper(),
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(asked).toEqual([{ ids: ['run-b', 'run-a'] }])
  })

  it('is disabled when fewer than 2 ids provided', () => {
    const { result } = renderHook(() => useRunCompare(['run-a']), { wrapper: makeWrapper() })
    expect(result.current.fetchStatus).toBe('idle')
  })
})
