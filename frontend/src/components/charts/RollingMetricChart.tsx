/**
 * RollingMetricChart: Sharpe ratio over 63 days and drawdown over time.
 *
 * Architecture:
 *   RollingMetricChart (outer) — renders ChartFrame, calls useChartTheme()
 *   RollingMetricChartInner   — accesses ChartFrameCtx, owns the ECharts lifecycle
 *
 * Both series come from the server. The drawdown is the one from the highest equity so far, not
 * of a window. They are joined by date.
 *
 * CRITICAL:
 *   - connectNulls: false on BOTH series
 *   - drawdown yAxis: max: 0 (0 at top, depth reads downward)
 *
 * Does NOT: fetch data, compute a metric.
 */
import { useEffect, useRef } from 'react'
import type { ECharts } from '@/lib/echarts-setup'
import { echarts } from '@/lib/echarts-setup'
import { ChartFrame, useChartFrame } from '@/components/charts/ChartFrame'
import { useChartTheme, type EChartsTheme } from '@/lib/chart-theme'
import { dec, fmtDate, pct } from '@/lib/fmt'
import { valuesOn } from '@/lib/series'
import type { components } from '@/api/schema'

type ColumnarSeries = components['schemas']['ColumnarSeries']

const SHARPE = 'Sharpe (63 days)'
const DRAWDOWN = 'Drawdown'

// ---------------------------------------------------------------------------
// Props
// ---------------------------------------------------------------------------

interface RollingMetricChartInnerProps {
  sharpe: ColumnarSeries
  drawdown: ColumnarSeries
  theme: EChartsTheme
}

interface RollingMetricChartProps {
  sharpe: ColumnarSeries
  drawdown: ColumnarSeries
  title?: string
  height?: number | string
  loading?: boolean
  error?: Error | null
}

// ---------------------------------------------------------------------------
// Inner component — owns ECharts lifecycle, accesses ChartFrameContext
// ---------------------------------------------------------------------------

function RollingMetricChartInner({ sharpe, drawdown, theme }: RollingMetricChartInnerProps) {
  const divRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<ECharts | null>(null)
  const ctx = useChartFrame()

  useEffect(() => {
    if (!divRef.current) return

    const chart = echarts.init(divRef.current, null, { renderer: 'canvas' })
    chartRef.current = chart
    ctx?.onChartReady(chart)

    const dates = drawdown.index
    const axisText = {
      color: theme.secondaryText,
      fontFamily: theme.monoFont,
      fontSize: 11,
    }

    const yAxes = [
      {
        type: 'value' as const,
        name: 'Sharpe',
        axisLabel: { ...axisText, formatter: (v: number) => v.toFixed(2) },
        axisPointer: {
          label: { formatter: (p: { value: number }) => Number(p.value).toFixed(2) },
        },
        splitLine: { lineStyle: { color: theme.gridlineColor } },
      },
      {
        type: 'value' as const,
        name: 'Drawdown',
        max: 0,
        splitNumber: 4,
        minInterval: 0.02,
        axisLabel: { ...axisText, formatter: (v: number) => pct(v, 1) },
        axisPointer: {
          label: { formatter: (p: { value: number }) => pct(Number(p.value), 1) },
        },
        splitLine: { show: false },
      },
    ]

    const series = [
      {
        type: 'line' as const,
        name: SHARPE,
        data: valuesOn(dates, sharpe, 'value'),
        color: theme.amber,
        connectNulls: false,
        showSymbol: false,
        yAxisIndex: 0,
        markLine: {
          silent: true,
          data: [{ yAxis: 0 }],
          lineStyle: { type: 'dashed' as const, color: theme.secondaryText },
        },
      },
      {
        type: 'line' as const,
        name: DRAWDOWN,
        data: valuesOn(dates, drawdown, 'value'),
        color: theme.loss,
        areaStyle: { color: theme.lossFill },
        connectNulls: false,
        showSymbol: false,
        yAxisIndex: 1,
      },
    ]

    chart.setOption({
      animation: true,
      backgroundColor: 'transparent',
      grid: { left: 60, right: 60, top: '12%', bottom: '10%' },
      legend: { show: true },
      tooltip: {
        trigger: 'axis',
        axisPointer: {
          type: 'cross',
          lineStyle: { color: theme.gridlineColor },
          label: {
            backgroundColor: theme.tooltip.backgroundColor,
            color: theme.secondaryText,
            fontSize: 10,
            fontFamily: theme.monoFont,
            formatter: (p: { value: number | string }) =>
              typeof p.value === 'number' && p.value > 1e9 ? fmtDate(p.value) : String(p.value),
          },
        },
        backgroundColor: theme.tooltip.backgroundColor,
        borderColor: theme.tooltip.borderColor,
        textStyle: {
          color: theme.tooltip.textStyle.color,
          fontFamily: theme.monoFont,
          fontSize: 12,
        },
        formatter: (params: unknown) => {
          const items = (Array.isArray(params) ? params : [params]) as Array<{
            seriesName?: string
            axisValue?: string | number
            value?: number | [number, number] | null
            marker?: string
          }>
          const axisRaw =
            items[0]?.axisValue ?? (Array.isArray(items[0]?.value) ? items[0]?.value[0] : undefined)
          const axisMs = typeof axisRaw === 'number' ? axisRaw : Number(axisRaw)
          const date = Number.isFinite(axisMs) ? fmtDate(axisMs) : String(axisRaw ?? '')
          const lines = items.map((p) => {
            const raw = Array.isArray(p.value) ? p.value[1] : p.value
            const shown =
              raw == null ? '\u2014' : p.seriesName === DRAWDOWN ? pct(raw, 2) : dec(raw, 2)
            return `${p.marker ?? ''}${p.seriesName}: ${shown}`
          })
          return [date, ...lines].join('<br/>')
        },
      },
      xAxis: {
        type: 'category' as const,
        data: dates,
        axisLabel: {
          color: theme.secondaryText,
          fontFamily: theme.monoFont,
          fontSize: 11,
          formatter: (value: number) => fmtDate(value),
        },
        axisPointer: {
          label: { formatter: (p: { value: number }) => fmtDate(p.value) },
        },
      },
      yAxis: yAxes,
      series,
    })

    const handleResize = () => chart.resize()
    globalThis.addEventListener('resize', handleResize)

    return () => {
      globalThis.removeEventListener('resize', handleResize)
      chart.dispose()
    }
  }, [sharpe, drawdown, theme, ctx])

  return <div ref={divRef} style={{ width: '100%', height: '100%' }} />
}

// ---------------------------------------------------------------------------
// Outer component — renders ChartFrame, passes theme to inner
// ---------------------------------------------------------------------------

export function RollingMetricChart({
  sharpe,
  drawdown,
  title,
  height = 280,
  loading,
  error,
}: RollingMetricChartProps) {
  const theme = useChartTheme()

  return (
    <ChartFrame title={title} height={height} loading={loading} error={error}>
      <RollingMetricChartInner sharpe={sharpe} drawdown={drawdown} theme={theme} />
    </ChartFrame>
  )
}
