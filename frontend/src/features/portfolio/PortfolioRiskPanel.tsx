import { MetricGrid } from '@/components/data/MetricGrid'
import { AssetRiskBarChart } from '@/components/charts/AssetRiskBarChart'
import { ContributionToRiskChart } from '@/components/charts/ContributionToRiskChart'
import { RiskMeasureTable } from '@/features/portfolio/RiskMeasureTable'
import { VarBacktestTable } from '@/features/portfolio/VarBacktestTable'
import { displayName } from '@/lib/commodity'
import type { components } from '@/api/schema'

type RiskReportResponse = components['schemas']['RiskReportResponse']

interface PortfolioRiskPanelProps {
  risk: RiskReportResponse | null
  loading?: boolean
}

const HEADING = 'mb-2 font-mono text-xs uppercase text-text-secondary'

/** Assets that a figure leaves out, so that it is not read as the whole portfolio. */
function ExcludedAssets({ from, assets }: { from: string; assets: string[] | undefined }) {
  if (!assets || assets.length === 0) return null
  return (
    <p className="mt-2 font-mono text-xs text-warn">
      Excluded from {from}: {assets.map(displayName).join(', ')}
    </p>
  )
}

export function PortfolioRiskPanel({ risk, loading }: PortfolioRiskPanelProps) {
  const assetsWithVar = Object.entries(risk?.asset_var_99 ?? {})
    .filter(([, value]) => value !== null)
    .map(([asset]) => asset)
    .sort()

  return (
    <div className="flex flex-col gap-4">
      <div>
        <p className={HEADING}>Risk Metrics</p>
        {loading ? <MetricGrid loading metrics={[]} /> : risk && <RiskMeasureTable risk={risk} />}
      </div>
      <div>
        <p className={HEADING}>VaR backtest (Kupiec, Christoffersen)</p>
        {loading ? (
          <MetricGrid loading metrics={[]} />
        ) : (
          risk && <VarBacktestTable backtest={risk.var_backtest} />
        )}
      </div>
      <div>
        <MetricGrid
          loading={loading}
          columns={4}
          metrics={[
            {
              label: 'DIVERSIFICATION',
              value: risk?.portfolio_diversification_benefit,
              format: 'ratio',
              tone: 'neutral',
              hint: 'Ratio of standalone asset VaR to portfolio VaR',
            },
          ]}
        />
        <ExcludedAssets from="the diversification ratio" assets={risk?.diversification_excluded} />
      </div>
      {risk && assetsWithVar.length > 0 && (
        <AssetRiskBarChart
          assetVar99={risk.asset_var_99}
          assets={assetsWithVar}
          title="Per-Asset VaR 99% (Strategy P&L)"
          height={220}
          loading={loading}
        />
      )}
      <div>
        <ContributionToRiskChart
          data={risk?.asset_contribution_to_vol_pct ?? {}}
          loading={loading}
        />
        <ExcludedAssets from="the contributions" assets={risk?.ctr_excluded} />
      </div>
      <div>
        <p className={HEADING}>Notional Exposure</p>
        <MetricGrid
          loading={loading}
          columns={4}
          metrics={[
            {
              label: 'GROSS NOTIONAL',
              value: risk?.total_avg_gross_notional,
              format: 'compactUsd',
              tone: 'neutral',
            },
            {
              label: 'NET NOTIONAL',
              value: risk?.total_avg_net_notional,
              format: 'compactUsd',
            },
          ]}
        />
      </div>
    </div>
  )
}
