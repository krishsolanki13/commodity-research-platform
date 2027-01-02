/**
 * RunTradesTab — paginated trade log with direction/forceClosed filters.
 * Filters are component state — NOT in URL (tab is already URL-synced).
 * Filtering is server-side via ?direction= and ?force_closed= query params.
 *
 * The statistics come from the server and cover all trades of the filter, whatever the page.
 */
import { useState } from 'react'
import { useRunTrades } from '@/api/hooks'
import { TradeTable, type TradeStats } from '@/components/data/TradeTable'

/** While the trades of a filter load there is nothing to count, which is not a count of 0. */
const NO_STATS: TradeStats = {
  n_trades: null,
  avg_duration_bars: null,
  avg_win: null,
  avg_loss: null,
  largest_win: null,
  largest_loss: null,
}

interface RunTradesTabProps {
  runId: string
}

export function RunTradesTab({ runId }: RunTradesTabProps) {
  const [page, setPage] = useState(1)
  const [direction, setDirection] = useState<'all' | 'long' | 'short'>('all')
  const [forceClosed, setForceClosed] = useState<boolean | null>(null)

  const tradesQuery = useRunTrades(
    runId,
    page,
    direction !== 'all' ? direction : undefined,
    forceClosed ?? undefined
  )

  function handleDirectionChange(d: 'all' | 'long' | 'short') {
    setPage(1)
    setDirection(d)
  }

  function handleForceClosedChange(v: boolean | null) {
    setPage(1)
    setForceClosed(v)
  }

  return (
    <TradeTable
      runId={runId}
      trades={tradesQuery.data?.trades ?? []}
      page={page}
      pageSize={tradesQuery.data?.page_size ?? 100}
      total={tradesQuery.data?.total ?? 0}
      stats={tradesQuery.data?.stats ?? NO_STATS}
      onPage={setPage}
      direction={direction}
      onDirectionChange={handleDirectionChange}
      forceClosed={forceClosed}
      onForceClosedChange={handleForceClosedChange}
      loading={tradesQuery.isLoading}
      className="w-full"
    />
  )
}
