import { useCOTData } from '@/api/hooks'
import { COTPositioningChart } from '@/components/charts/COTPositioningChart'

interface COTDataPanelProps {
  asset: string | null
}

export function COTDataPanel({ asset }: COTDataPanelProps) {
  const { data: cot, isLoading } = useCOTData(asset)

  if (!asset) return null

  if (isLoading) {
    return <div className="h-64 animate-pulse rounded border border-border-default bg-bg-raised" />
  }

  if (cot && !cot.available) {
    return (
      <div className="rounded border border-border-default bg-bg-panel px-4 py-8 text-center">
        <p className="text-sm font-medium text-text-primary">No COT data available</p>
        <p className="mt-1 text-xs text-text-secondary">
          No positioning reports are stored for this asset.
        </p>
      </div>
    )
  }

  if (!cot?.records?.length) {
    return (
      <div className="rounded border border-border-default bg-bg-panel px-4 py-8 text-center">
        <p className="text-sm text-text-secondary">No COT records for this asset.</p>
      </div>
    )
  }

  return <COTPositioningChart records={cot.records} />
}
