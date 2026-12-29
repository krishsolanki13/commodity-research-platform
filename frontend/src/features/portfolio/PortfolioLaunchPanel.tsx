import { useEffect, useRef, useState } from 'react'
import { usePortfolioLaunch, usePortfolioStatus } from '@/api/hooks'
import { ErrorState } from '@/components/layout/ErrorState'
import { RequestError } from '@/components/layout/RequestError'
import { isValidIsoDate } from '@/features/portfolio/portfolioUrlState'
import { Button } from '@/ui/button'
import type { components } from '@/api/schema'

type PortfolioLaunchRequest = components['schemas']['PortfolioLaunchRequest']

interface PortfolioLaunchPanelProps {
  strategy: string
  /** Default parameters of the strategy; null until the catalog is loaded. */
  params: Record<string, unknown> | null
  sizingMethod: 'fixed_notional' | 'volatility_scaled'
  initialCapital: number
  targetAnnualVol: number
  fromDate?: string
  toDate?: string
  onLaunched: (runId: string) => void
}

export function PortfolioLaunchPanel({
  strategy,
  params,
  sizingMethod,
  initialCapital,
  targetAnnualVol,
  fromDate = '',
  toDate = '',
  onLaunched,
}: PortfolioLaunchPanelProps) {
  const [pollingRunId, setPollingRunId] = useState<string | null>(null)
  const [launchTime, setLaunchTime] = useState<number | null>(null)
  const [elapsed, setElapsed] = useState(0)

  const launch = usePortfolioLaunch()
  const status = usePortfolioStatus(pollingRunId)
  const reportedRunId = useRef<string | null>(null)

  useEffect(() => {
    if (!launchTime) return
    const id = setInterval(() => {
      setElapsed(Math.floor((Date.now() - launchTime) / 1000))
    }, 1000)
    return () => clearInterval(id)
  }, [launchTime])

  useEffect(() => {
    // The parent passes a new function on each render and renders again when told of the run, so
    // each launch is reported only once
    if (
      status.data?.status === 'complete' &&
      pollingRunId &&
      reportedRunId.current !== pollingRunId
    ) {
      reportedRunId.current = pollingRunId
      // Prefer a clean artifact id from status when present; else strip poll_ prefix
      const statusRunId = status.data.run_id
      const artifactId = (
        statusRunId && !statusRunId.startsWith('poll_') ? statusRunId : pollingRunId
      ).replace(/^poll_/, '')
      onLaunched(artifactId)
    }
  }, [status.data?.status, status.data?.run_id, pollingRunId, onLaunched])

  async function handleLaunch() {
    if (!params) return
    const validFrom = fromDate && isValidIsoDate(fromDate) ? fromDate : ''
    const validTo = toDate && isValidIsoDate(toDate) ? toDate : ''
    // Drop both if order is inverted — matches inline validation message
    const ordered =
      !validFrom || !validTo || validTo >= validFrom
        ? { from: validFrom, to: validTo }
        : { from: '', to: '' }

    const request: PortfolioLaunchRequest = {
      strategy,
      params,
      initial_capital_per_asset: initialCapital,
      commission_per_trade: 5,
      slippage_ticks: 1,
      sizing_method: sizingMethod,
      notional_usd: 100_000,
      target_annual_vol: targetAnnualVol,
      ...(ordered.from ? { from_date: ordered.from } : {}),
      ...(ordered.to ? { to_date: ordered.to } : {}),
    }
    try {
      const result = await launch.mutateAsync(request)
      setPollingRunId(result.run_id)
      setLaunchTime(Date.now())
      setElapsed(0)
    } catch {
      // Shown below the button through launch.error
      setPollingRunId(null)
    }
  }

  function handleTryAgain() {
    setPollingRunId(null)
    setLaunchTime(null)
    setElapsed(0)
  }

  const pollStatus = status.data?.status
  const isPolling = !!pollingRunId && pollStatus !== 'complete'
  // A target of zero would size every position at zero
  const sizingMissing = sizingMethod === 'volatility_scaled' && !(targetAnnualVol > 0)
  const buttonDisabled =
    !params || sizingMissing || launch.isPending || (!!pollingRunId && pollStatus !== 'failed')

  return (
    <div className="flex flex-col gap-3">
      <Button
        variant="primary"
        onClick={() => void handleLaunch()}
        disabled={buttonDisabled}
        className="w-full"
      >
        {launch.isPending ? 'Launching…' : 'Launch Portfolio Backtest'}
      </Button>

      <RequestError error={launch.error} />

      {isPolling && pollStatus === 'queued' && (
        <p className="font-mono text-xs text-text-secondary">Queued…</p>
      )}
      {isPolling && pollStatus === 'running' && (
        <p className="font-mono text-xs text-text-secondary">Running… {elapsed}s</p>
      )}
      {isPolling && pollStatus === 'persisting' && (
        <p className="font-mono text-xs text-text-secondary">Saving… {elapsed}s</p>
      )}
      {isPolling && pollStatus === 'failed' && (
        <div className="flex flex-col gap-2">
          <ErrorState error={{ message: status.data?.error ?? 'Portfolio run failed' }} compact />
          <Button variant="outline" size="sm" onClick={handleTryAgain}>
            Try again
          </Button>
        </div>
      )}

      <p className="font-mono text-xs text-text-secondary">
        Runs all 6 assets with {strategy} strategy. ~30–60s typical.
      </p>
    </div>
  )
}
