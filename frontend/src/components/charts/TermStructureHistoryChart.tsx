/**
 * TermStructureHistoryChart — dual-pane slope + roll-yield history.
 *
 * Architecture (same as PriceChart):
 *   TermStructureHistoryChart (outer) — ChartFrame chrome + useChartTheme()
 *   TermStructureHistoryChartInner   — owns ECharts lifecycle via ChartFrame context
 *
 * CRITICAL:
 *   - xAxis type: 'time' (observation dates as epoch-ms)
 *   - connectNulls: false on BOTH series
 *   - a date without a valid curve stays in the data as null, so the line breaks there
 *   - ISO observation_date → epoch-ms before feeding ECharts
 *
 * Does NOT: fetch data, sample monthly dates, call TermStructureAnalyzer.
 */
import { useEffect, useRef } from 'react'
import type { ECharts } from '@/lib/echarts-setup'
import { echarts } from '@/lib/echarts-setup'
import { ChartFrame, useChartFrame } from '@/components/charts/ChartFrame'
import { useChartTheme, type EChartsTheme } from '@/lib/chart-theme'
import type { ApiClientError } from '@/api/client'
import type { components } from '@/api/schema'

type TermStructureSnapshotSummary = components['schemas']['TermStructureSnapshotSummary']

interface EChartsTooltipParams {
  seriesName?: string
  seriesIndex?: number
  value?: number | string | null | unknown[]
  axisValue?: string | number
  marker?: string
  color?: string
}

export interface TermStructureHistoryChartProps {
  snapshots: TermStructureSnapshotSummary[]
  title?: string
  height?: number | string
  loading?: boolean
  error?: ApiClientError | Error | null
  syncGroup?: string
  onRetry?: () => void
  showRegimeBands?: boolean // default: true
}

interface InnerProps {
  snapshots: TermStructureSnapshotSummary[]
  theme: EChartsTheme
  showRegimeBands: boolean
}

function buildRegimeBands(
  snapshots: TermStructureSnapshotSummary[],
  amberHex: string,
  gainHex: string,
  gridIndex: number
) {
  if (snapshots.length < 2) return []

  const bands: Array<{ start: number; end: number; regime: string | null }> = []
  let currentRegime = snapshots[0].regime
  let startIdx = 0

  for (let i = 1; i <= snapshots.length; i++) {
    const snap = snapshots[i]
    if (!snap || snap.regime !== currentRegime) {
      // A band reaches the next date only when that date has a curve too
      const endIdx = snap && snap.valid ? i : i - 1
      bands.push({
        start: new Date(snapshots[startIdx].observation_date).getTime(),
        end: new Date(snapshots[endIdx].observation_date).getTime(),
        regime: currentRegime,
      })
      if (snap) {
        currentRegime = snap.regime
        startIdx = i
      }
    }
  }

  const toMarkAreaData = (bs: typeof bands) => bs.map((b) => [{ xAxis: b.start }, { xAxis: b.end }])

  return [
    {
      type: 'line' as const,
      data: [] as never[],
      xAxisIndex: gridIndex,
      yAxisIndex: gridIndex,
      markArea: {
        silent: true,
        itemStyle: { color: amberHex + '26' }, // ~15% opacity — contango
        data: toMarkAreaData(bands.filter((b) => b.regime === 'contango')),
      },
    },
    {
      type: 'line' as const,
      data: [] as never[],
      xAxisIndex: gridIndex,
      yAxisIndex: gridIndex,
      markArea: {
        silent: true,
        itemStyle: { color: gainHex + '1F' }, // ~12% opacity — backwardation
        data: toMarkAreaData(bands.filter((b) => b.regime === 'backwardation')),
      },
    },
  ]
}

type SeriesPoint = [number, number | null] | { value: [number, number]; symbol: string }

/** One point per date. A value between two gaps has no line, so it gets a mark of its own. */
function toSeries(index: number[], values: (number | null)[]): SeriesPoint[] {
  return values.map((value, i) => {
    const alone = (values[i - 1] ?? null) === null && (values[i + 1] ?? null) === null
    return value !== null && alone
      ? { value: [index[i], value], symbol: 'circle' }
      : [index[i], value]
  })
}

function TermStructureHistoryChartInner({ snapshots, theme, showRegimeBands }: InnerProps) {
  const divRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<ECharts | null>(null)
  const ctx = useChartFrame()

  useEffect(() => {
    if (!divRef.current) return

    const chart = echarts.init(divRef.current, null, { renderer: 'canvas' })
    chartRef.current = chart
    ctx?.onChartReady(chart)

    const index = snapshots.map((s) => new Date(s.observation_date).getTime())

    const slopeData = toSeries(
      index,
      snapshots.map((s) => (s.valid ? s.annualized_slope_pct : null))
    )

    const rollData = toSeries(
      index,
      snapshots.map((s) => (s.valid ? s.roll_yield_annualized : null))
    )

    chart.setOption({
      animation: true,
      backgroundColor: 'transparent',
      grid: [
        { top: '5%', height: '42%', left: 64, right: 16 },
        { top: '55%', left: 64, right: 16, bottom: 60 },
      ],
      xAxis: [
        {
          type: 'time',
          gridIndex: 0,
          axisLabel: { show: false },
          axisLine: { lineStyle: { color: theme.gridlineColor } },
          splitLine: { show: false },
        },
        {
          type: 'time',
          gridIndex: 1,
          axisLabel: {
            color: theme.secondaryText,
            fontSize: 10,
            fontFamily: theme.monoFont,
            formatter: (v: number) => new Date(v).toISOString().slice(0, 10),
          },
          axisLine: { lineStyle: { color: theme.gridlineColor } },
          splitLine: { show: false },
        },
      ],
      yAxis: [
        {
          type: 'value',
          gridIndex: 0,
          axisLabel: {
            color: theme.secondaryText,
            fontSize: 10,
            fontFamily: theme.monoFont,
            formatter: (v: number) => `${(v * 100).toFixed(1)}%`,
          },
          splitLine: { lineStyle: { color: theme.gridlineColor, opacity: 0.3 } },
        },
        {
          type: 'value',
          gridIndex: 1,
          axisLabel: {
            color: theme.secondaryText,
            fontSize: 10,
            fontFamily: theme.monoFont,
            formatter: (v: number) => `${(v * 100).toFixed(1)}%`,
          },
          splitLine: { lineStyle: { color: theme.gridlineColor, opacity: 0.3 } },
        },
      ],
      dataZoom: [
        {
          type: 'slider',
          xAxisIndex: [0, 1],
          bottom: 8,
          height: 16,
          borderColor: theme.gridlineColor,
          fillerColor: `${theme.amber}22`,
          handleStyle: { color: theme.amber },
        },
        {
          type: 'inside',
          xAxisIndex: [0, 1],
        },
      ],
      tooltip: {
        // Dual-pane (two xAxes): axis trigger only includes series for the hovered
        // pane. Resolve both Slope and Roll Yield from snapshots so the card always
        // shows both series for the same date.
        trigger: 'axis',
        axisPointer: {
          type: 'cross',
          lineStyle: { color: theme.gridlineColor },
          label: {
            backgroundColor: theme.tooltip.backgroundColor,
            color: theme.secondaryText,
            fontSize: 10,
            fontFamily: theme.monoFont,
          },
        },
        backgroundColor: theme.tooltip.backgroundColor,
        borderColor: theme.tooltip.borderColor,
        textStyle: {
          color: theme.tooltip.textStyle.color,
          fontFamily: theme.monoFont,
          fontSize: 11,
        },
        formatter: (params: EChartsTooltipParams | EChartsTooltipParams[]) => {
          const items = Array.isArray(params) ? params : [params]
          if (!items.length) return ''
          const axisRaw = items[0]?.axisValue
          const axisMs = typeof axisRaw === 'number' ? axisRaw : Number(axisRaw)
          const dateLabel = Number.isFinite(axisMs)
            ? new Date(axisMs).toISOString().slice(0, 10)
            : String(axisRaw ?? '')

          const formatPctYr = (v: number | null | undefined) => {
            if (v == null || !Number.isFinite(Number(v))) return '—'
            // Values are decimal fractions (0.0493 → 4.93%/yr)
            return `${(Number(v) * 100).toFixed(2)}%/yr`
          }

          const snap = Number.isFinite(axisMs)
            ? snapshots.find((s) => new Date(s.observation_date).getTime() === axisMs)
            : undefined

          const byName = new Map<string, number | null>()
          for (const p of items) {
            if (p.seriesName !== 'Slope %/yr' && p.seriesName !== 'Roll Yield %/yr') continue
            let v: unknown = p.value
            if (Array.isArray(p.value)) {
              const arr = p.value
              v = arr[arr.length - 1]
            }
            const num = v == null ? null : Number(v)
            byName.set(p.seriesName, num != null && Number.isFinite(num) ? num : null)
          }

          const slope = byName.get('Slope %/yr') ?? snap?.annualized_slope_pct ?? null
          const roll = byName.get('Roll Yield %/yr') ?? snap?.roll_yield_annualized ?? null

          const slopeItem =
            items.find(
              (p: EChartsTooltipParams) =>
                p.seriesIndex === 0 || p.seriesName?.toLowerCase().includes('slope')
            ) ?? items[0]
          const rollItem =
            items.find(
              (p: EChartsTooltipParams) =>
                p.seriesIndex === 1 || p.seriesName?.toLowerCase().includes('roll')
            ) ?? items[1]
          const slopeMarker = slopeItem?.marker ?? '● '
          const rollMarker =
            rollItem?.marker ??
            `<span style="display:inline-block;margin-right:4px;border-radius:50%;width:10px;height:10px;background-color:${theme.amber};"></span>`
          return [
            dateLabel,
            `${slopeMarker}Slope %/yr: ${formatPctYr(slope)}`,
            `${rollMarker}Roll Yield %/yr: ${formatPctYr(roll)}`,
          ].join('<br/>')
        },
      },
      series: [
        {
          name: 'Slope %/yr',
          type: 'line',
          xAxisIndex: 0,
          yAxisIndex: 0,
          data: slopeData,
          connectNulls: false,
          symbol: 'none',
          lineStyle: { color: theme.amber, width: 1.5 },
          itemStyle: { color: theme.amber },
          markLine: {
            silent: true,
            symbol: 'none',
            data: [{ yAxis: 0 }],
            lineStyle: { color: theme.secondaryText, type: 'solid', width: 1, opacity: 0.4 },
          },
        },
        {
          name: 'Roll Yield %/yr',
          type: 'line',
          xAxisIndex: 1,
          yAxisIndex: 1,
          data: rollData,
          connectNulls: false,
          symbol: 'none',
          lineStyle: { color: theme.amber, width: 1.5 },
          itemStyle: { color: theme.amber },
          markLine: {
            silent: true,
            symbol: 'none',
            data: [{ yAxis: 0 }],
            lineStyle: { color: theme.secondaryText, type: 'solid', width: 1, opacity: 0.4 },
          },
        },
        ...(showRegimeBands
          ? [
              ...buildRegimeBands(snapshots, theme.amber, theme.gain, 0),
              ...buildRegimeBands(snapshots, theme.amber, theme.gain, 1),
            ]
          : []),
      ],
    })

    const handleResize = () => chart.resize()
    globalThis.addEventListener('resize', handleResize)

    return () => {
      globalThis.removeEventListener('resize', handleResize)
      chart.dispose()
    }
  }, [snapshots, theme, showRegimeBands, ctx])

  return <div ref={divRef} style={{ width: '100%', height: '100%' }} />
}

export function TermStructureHistoryChart({
  snapshots,
  title,
  height = 320,
  loading,
  error,
  syncGroup,
  onRetry,
  showRegimeBands = true,
}: TermStructureHistoryChartProps) {
  const theme = useChartTheme()
  const isEmpty = !loading && !error && !snapshots.some((s) => s.valid)

  return (
    <>
      <ChartFrame
        height={height}
        title={title}
        loading={loading}
        error={error}
        empty={
          isEmpty
            ? {
                message:
                  snapshots.length === 0
                    ? 'No history data available for this asset.'
                    : 'No date in this period has a valid futures curve.',
              }
            : undefined
        }
        syncGroup={syncGroup}
        onRetry={onRetry}
      >
        {!isEmpty && (
          <TermStructureHistoryChartInner
            snapshots={snapshots}
            theme={theme}
            showRegimeBands={showRegimeBands}
          />
        )}
      </ChartFrame>
      {showRegimeBands !== false && snapshots.length >= 2 && (
        <div className="mt-2 flex items-center gap-4 px-2 text-xs text-text-secondary">
          <span className="gap-1.5 flex items-center">
            {/* Same amber/gain tokens + opacity suffixes as markArea itemStyle */}
            <span
              className="inline-block h-3 w-6 rounded-sm"
              style={{ backgroundColor: theme.amber + '26' }}
            />
            Contango
          </span>
          <span className="gap-1.5 flex items-center">
            <span
              className="inline-block h-3 w-6 rounded-sm"
              style={{ backgroundColor: theme.gain + '1F' }}
            />
            Backwardation
          </span>
        </div>
      )}
    </>
  )
}
