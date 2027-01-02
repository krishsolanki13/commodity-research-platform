import { useAssets } from '@/api/hooks/useAssets'
import { useDataStatus } from '@/api/hooks/useDataStatus'
import { useIngestMutation } from '@/api/hooks/useIngestMutation'
import { MetricGrid } from '@/components/data/MetricGrid'
import type { MetricStatProps } from '@/components/data/MetricStat'
import { Button } from '@/ui/button'
import { Tooltip, TooltipTrigger, TooltipContent, TooltipProvider } from '@/ui/tooltip'
import { RANGE_PRESETS } from '@/lib/date-range'
import type { RangePreset } from '@/lib/date-range'
import { useUrlState } from '@/lib/useUrlState'
import { z } from 'zod'
import { cn } from '@/lib/cn'
import { fmt } from '@/lib/fmt'

const rangeSchema = z.object({
  range: z.enum(['1M', '3M', '6M', '1Y', '3Y', '5Y', 'MAX']).default('1Y'),
})

export function UniverseStatsBar() {
  const { data: universe, isLoading: universeLoading } = useAssets()
  const { data: status } = useDataStatus()
  const ingest = useIngestMutation()
  const [{ range }, setUrlState] = useUrlState(rangeSchema, { range: '1Y' })
  const metrics: MetricStatProps[] = [
    {
      label: 'ASSETS TRACKED',
      value: universe?.assets.length ?? null,
      format: 'integer',
      tone: 'neutral',
    },
    {
      label: 'PRICES TO',
      value: universe?.prices_to ?? null,
      format: 'raw',
      tone: 'neutral',
      hint: 'The oldest last price date of the markets',
    },
    {
      label: 'DATA FILES WRITTEN',
      value: universe?.last_ingestion ? fmt.utcMinute(universe.last_ingestion) : null,
      format: 'raw',
      tone: 'neutral',
      hint: 'When the newest processed price file was written',
    },
    {
      label: 'FLAGGED ANOMALIES',
      value: status?.total_flags ?? null,
      format: 'integer',
      tone: 'neutral',
      hint: 'Bars with a duplicate date, a high under the low, or a move of more than 15% in a day',
    },
    {
      label: 'RUNS TOTAL',
      value: universe?.total_runs ?? null,
      format: 'integer',
      tone: 'neutral',
    },
  ]

  function handleRange(r: RangePreset) {
    setUrlState({ range: r })
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold text-text-emphasis">Market Overview</h1>
        <div className="flex items-center gap-3">
          <div className="flex overflow-hidden rounded-sm border border-border-strong">
            {RANGE_PRESETS.map((r) => (
              <button
                key={r}
                onClick={() => handleRange(r)}
                aria-pressed={range === r}
                className={cn(
                  'border-r border-border-strong px-2 py-1 font-mono text-xs last:border-r-0',
                  'transition-colors duration-fast',
                  range === r
                    ? 'bg-accent font-medium text-bg-app'
                    : 'bg-bg-app text-text-secondary hover:bg-bg-hover hover:text-text-primary'
                )}
              >
                {r}
              </button>
            ))}
          </div>
          <TooltipProvider>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => ingest.mutate({ asset: null })}
                  disabled={ingest.isPending}
                >
                  {ingest.isPending ? 'Reloading\u2026' : 'Reload from disk'}
                </Button>
              </TooltipTrigger>
              <TooltipContent>
                Reads the local price files again. Nothing is downloaded: for new prices run
                scripts/acquire_data.py in a terminal.
              </TooltipContent>
            </Tooltip>
          </TooltipProvider>
          {ingest.isSuccess && (
            <span className="ml-2 text-xs text-text-secondary">
              {ingest.data.assets_ingested.length} markets reloaded
            </span>
          )}
        </div>
      </div>
      <MetricGrid metrics={metrics} columns={5} loading={universeLoading} />
    </div>
  )
}
