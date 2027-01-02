import { useReturnDistribution } from '@/api/hooks/useReturnDistribution'
import { ReturnHistogram } from '@/components/charts/ReturnHistogram'
import { percent } from '@/lib/fmt'

interface AssetDistributionPanelProps {
  asset: string
  fromDate: string
  toDate: string
}

export function AssetDistributionPanel({ asset, fromDate, toDate }: AssetDistributionPanelProps) {
  const { data, isLoading, error } = useReturnDistribution(asset, fromDate, toDate)

  return (
    <div className="flex flex-col gap-2">
      <ReturnHistogram
        distribution={data ?? null}
        height={250}
        title="Return Distribution"
        loading={isLoading}
        error={error}
      />
      {data && data.mean !== null && data.median !== null && (
        <p className="font-mono text-xs text-text-secondary">
          {data.n.toLocaleString('en-US')} daily returns. Mean {percent(data.mean, { decimals: 3 })}
          , median {percent(data.median, { decimals: 3 })}. The first and the last bar reach to the
          smallest and the largest return.
        </p>
      )}
    </div>
  )
}
