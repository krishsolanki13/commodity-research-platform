/**
 * StrategyBuilder (S4) — configure and launch a backtest from URL context.
 * Prefers URL-threaded `evaluation` (Issue T); falls back to F5 evaluate-chain cache.
 * Asset/strategy selectors are always visible for direct /backtest/new navigation.
 *
 * PATH A — ?evaluation=<JSON> from Workbench Configure Backtest → show IC context.
 * PATH B — no evaluation param (direct nav or evalOverride=1) → override / empty states.
 */
import { useState, useEffect } from 'react'
import { useSearchParams, useNavigate } from 'react-router-dom'
import { useAssets, useStrategies, useSignalEvaluate, useCurveCoverage } from '@/api/hooks'
import { AssetSelector } from '@/components/inputs/AssetSelector'
import { StrategyPicker } from '@/components/inputs/StrategyPicker'
import { ParamForm } from '@/components/inputs/ParamForm'
import { DateRangePicker } from '@/components/inputs/DateRangePicker'
import { EvalSummaryCard } from '@/features/backtest/EvalSummaryCard'
import {
  BacktestConfigPanel,
  DEFAULT_BACKTEST_CONFIG,
} from '@/features/backtest/BacktestConfigPanel'
import type { BacktestConfig } from '@/features/backtest/BacktestConfigPanel'
import { LaunchPanel } from '@/features/backtest/LaunchPanel'
import { Panel } from '@/ui/Panel'
import { safeJsonParse } from '@/lib/json'
import { evaluationFromLink, launchWindow, withWindow } from '@/lib/evaluation'
import { sameParams } from '@/lib/params'
import type { components } from '@/api/schema'

type BacktestLaunchRequest = components['schemas']['BacktestLaunchRequest']

export default function StrategyBuilder() {
  const [searchParams, setSearchParams] = useSearchParams()
  const navigate = useNavigate()
  const asset = searchParams.get('asset') ?? ''
  const strategy = searchParams.get('strategy') ?? ''
  const paramsJson = searchParams.get('params') ?? '{}'
  const evaluationJson = searchParams.get('evaluation')
  const evalOverrideParam = searchParams.get('evalOverride') === '1'
  const parsedParams = safeJsonParse<Record<string, unknown>>(paramsJson, {})
  const fromDate = searchParams.get('from_date') ?? '2015-01-01'
  const toDate = searchParams.get('to_date') ?? new Date().toISOString().slice(0, 10)

  // PATH A: evaluation in URL wins — show IC context even if evalOverride is also present
  const urlEvaluation = evaluationFromLink(evaluationJson)
  const evalOverride = evalOverrideParam && urlEvaluation === null

  const { data: assetsData } = useAssets()
  const { data: strategiesData } = useStrategies()
  const strategies = strategiesData?.strategies ?? []
  const selectedStrategy = strategies.find((s) => s.name === strategy)
  const { data: coverage } = useCurveCoverage(asset || null, strategy || null)
  const coverageStart =
    strategy === 'carry' && typeof coverage?.curve_coverage_start === 'string'
      ? coverage.curve_coverage_start
      : undefined

  // Prefer URL-threaded evaluation (Issue T); fall back to F5 evaluate-chain cache
  const cachedEval = useSignalEvaluate(asset, strategy, parsedParams)
  const cachedEvaluation = withWindow(cachedEval.data?.evaluation)
  const evaluation = evalOverride ? null : (urlEvaluation ?? cachedEvaluation)

  const [config, setConfig] = useState<BacktestConfig>(DEFAULT_BACKTEST_CONFIG)

  // The server evaluates the signal again on this window and stores the result with the run.
  // Without one the run is recorded as launched past the IC gate.
  const launchRequest: BacktestLaunchRequest = {
    asset,
    strategy,
    params: parsedParams,
    from_date: fromDate,
    to_date: toDate,
    initial_capital: config.initial_capital,
    commission_per_trade: config.commission_per_trade,
    slippage_ticks: config.slippage_ticks,
    sizing_method: config.sizing_method,
    notional_usd: config.notional_usd,
    target_annual_vol: config.target_annual_vol,
    evaluation_window: launchWindow(evaluation),
  }

  function patchParams(patch: Record<string, string | null>) {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        for (const [key, value] of Object.entries(patch)) {
          if (value === null || value === '') next.delete(key)
          else next.set(key, value)
        }
        return next
      },
      { replace: true }
    )
  }

  // The evaluation in the link belongs to one asset, strategy and parameter set, so a change
  // of any of them drops it. The dates of the backtest are not part of the signal.
  function handleAssetChange(nextAsset: string) {
    patchParams({ asset: nextAsset, ...(nextAsset !== asset && { evaluation: null }) })
  }

  function handleParamsChange(nextParams: Record<string, unknown>) {
    const defaults = selectedStrategy?.default_params ?? {}
    const unchanged = sameParams({ ...defaults, ...parsedParams }, { ...defaults, ...nextParams })
    patchParams({
      params: JSON.stringify(nextParams),
      ...(!unchanged && { evaluation: null }),
    })
  }

  function handleStrategyChange(nextStrategy: string) {
    const meta = strategies.find((s) => s.name === nextStrategy)
    const defaultParams = (meta?.default_params ?? {}) as Record<string, unknown>
    patchParams({
      strategy: nextStrategy,
      params: JSON.stringify(defaultParams),
      evaluation: null,
    })
  }

  useEffect(() => {
    if (!coverageStart) return
    if (fromDate < coverageStart) {
      patchParams({ from_date: coverageStart })
    }
    // patchParams is stable enough for URL writes; keyed on coverage/from
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [coverageStart, fromDate])

  function handleLaunched(runId: string) {
    void navigate(`/runs/${runId}`)
  }

  return (
    <div className="flex h-full flex-col overflow-hidden">
      {/* Title — fixed, does not scroll */}
      <div className="shrink-0 px-6 pb-4 pt-6">
        <h1 className="text-xl font-semibold text-text-primary">Strategy Builder</h1>
      </div>

      {/* Two-column body — fills remaining height */}
      <div className="grid min-h-0 flex-1 grid-cols-2 gap-6 overflow-hidden px-6 pb-6">
        {/* Left column — scrolls independently */}
        <div className="flex min-h-0 flex-col gap-4 overflow-y-auto">
          <Panel title="Strategy">
            <div className="flex flex-col gap-4">
              <AssetSelector
                value={asset || null}
                onChange={handleAssetChange}
                assets={assetsData?.assets ?? []}
                aria-label="Select asset"
              />
              <DateRangePicker
                value={{ from: fromDate, to: toDate }}
                onChange={({ from, to }) => patchParams({ from_date: from, to_date: to })}
                bounds={coverageStart ? { min: coverageStart } : undefined}
              />
              {coverageStart && (
                <p className="font-mono text-xs text-warn">
                  Carry requires futures curve data available from {coverageStart}
                </p>
              )}
              <StrategyPicker
                strategies={strategies}
                value={strategy || null}
                onChange={handleStrategyChange}
                asset={asset || null}
              />
              {strategy && (selectedStrategy?.params_schema?.length ?? 0) > 0 && (
                <ParamForm
                  schema={selectedStrategy?.params_schema ?? []}
                  values={parsedParams}
                  onChange={handleParamsChange}
                />
              )}
            </div>
          </Panel>

          <EvalSummaryCard
            evaluation={evaluation}
            evalOverride={evalOverride}
            asset={asset}
            strategy={strategy}
          />
          <BacktestConfigPanel
            asset={asset}
            strategy={strategy}
            params={parsedParams}
            onChange={setConfig}
          />
        </div>

        {/* Right column — does NOT scroll, stays fixed */}
        <div className="min-h-0 overflow-hidden">
          <LaunchPanel
            config={config}
            evalSummary={evaluation}
            evalOverride={evalOverride}
            launchRequest={launchRequest}
            onLaunched={handleLaunched}
          />
        </div>
      </div>
    </div>
  )
}
