/**
 * EquityCurveChart — portfolio/strategy equity curve with attached drawdown pane.
 *
 * Layout: two-pane (equity 65% + drawdown 20%) or single-pane (no drawdown prop).
 * Drawdown yAxis: max: 0 — forces 0 at the TOP of the pane so depth reads downward.
 *
 * CRITICAL: connectNulls: false on ALL series — gaps, never interpolation.
 *
 * Does NOT: compute drawdown from equity, fetch data.
 */
import { useEffect, useRef } from 'react'
import type { ECharts } from '@/lib/echarts-setup'
import { echarts } from '@/lib/echarts-setup'
import { ChartFrame, useChartFrame } from '@/components/charts/ChartFrame'
import { useChartTheme, type EChartsTheme } from '@/lib/chart-theme'
import { fmt, fmtDate } from '@/lib/fmt'
import { valuesOn } from '@/lib/series'
import type { ApiClientError } from '@/api/client'
import type { components } from '@/api/schema'

type ColumnarSeries = components['schemas']['ColumnarSeries']

// ---------------------------------------------------------------------------
// Props
// ---------------------------------------------------------------------------

interface EquityCurveChartInnerProps {
  equity: ColumnarSeries
  drawdown?: ColumnarSeries
  baseline?: number
  theme: EChartsTheme
}

interface EquityCurveChartProps {
  equity: ColumnarSeries
  drawdown?: ColumnarSeries
  baseline?: number
  // ChartFrame passthrough
  title?: string
  height?: number | string
  loading?: boolean
  error?: ApiClientError | Error | null
  syncGroup?: string
  onRetry?: () => void
}

// ---------------------------------------------------------------------------
// Inner component
// ---------------------------------------------------------------------------

function EquityCurveChartInner({ equity, drawdown, baseline, theme }: EquityCurveChartInnerProps) {
  const divRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<ECharts | null>(null)
  const ctx = useChartFrame()

  useEffect(() => {
    if (!divRef.current) return

    const chart = echarts.init(divRef.current, null, { renderer: 'canvas' })
    chartRef.current = chart
    ctx?.onChartReady(chart)

    const showDrawdown = !!drawdown
    const eqCols = equity.columns as Record<string, (number | null)[]>
    const eqValues = eqCols['value'] ?? []
    const eqIndex = equity.index

    // ---------------------------------------------------------------------------
    // Grid layout
    // ---------------------------------------------------------------------------
    const grids = showDrawdown
      ? [
          // Increase gap between panes so $0 / 0.0% labels do not overlap at the seam.
          { left: 70, right: 16, top: '5%', height: '56%' },
          { left: 70, right: 16, bottom: 50, height: '22%' },
        ]
      : [{ left: 70, right: 16, top: '5%', bottom: 60 }]

    // ---------------------------------------------------------------------------
    // X axes
    // ---------------------------------------------------------------------------
    const axisPointerLabel = {
      label: {
        formatter: (params: { value: number | string }) => {
          const ms = typeof params.value === 'string' ? Number(params.value) : params.value
          return fmtDate(ms)
        },
      },
    }

    const xAxes = showDrawdown
      ? [
          {
            gridIndex: 0,
            type: 'category' as const,
            data: eqIndex,
            axisLabel: { show: false },
            axisLine: { show: false },
            axisTick: { show: false },
            splitLine: { show: false },
            axisPointer: axisPointerLabel,
          },
          {
            gridIndex: 1,
            type: 'category' as const,
            data: eqIndex,
            axisLabel: {
              color: theme.secondaryText,
              fontFamily: theme.monoFont,
              fontSize: 11,
              formatter: (value: number) => fmtDate(value),
            },
            splitLine: { show: false },
            axisPointer: axisPointerLabel,
          },
        ]
      : [
          {
            type: 'category' as const,
            data: eqIndex,
            axisLabel: {
              color: theme.secondaryText,
              fontFamily: theme.monoFont,
              fontSize: 11,
              formatter: (value: number) => fmtDate(value),
            },
            axisPointer: axisPointerLabel,
          },
        ]

    // ---------------------------------------------------------------------------
    // Y axes
    // ---------------------------------------------------------------------------
    const equityYAxis = {
      gridIndex: 0,
      // Autoscale to data range so small equity moves are visible (not flat at $1M).
      min: 'dataMin' as const,
      max: 'dataMax' as const,
      boundaryGap: [0, '10%'] as [number, string],
      axisLabel: {
        color: theme.secondaryText,
        fontFamily: theme.monoFont,
        fontSize: 11,
        formatter: (v: number) =>
          v >= 1_000_000
            ? `$${(v / 1_000_000).toFixed(2)}M`
            : v >= 1_000
              ? `$${(v / 1_000).toFixed(0)}k`
              : `$${v}`,
      },
      splitLine: { lineStyle: { color: theme.gridlineColor } },
    }

    // CRITICAL: max: 0 — forces 0 at the top of the drawdown pane.
    // Negative drawdown values go DOWNWARD, matching visual expectation.
    const drawdownYAxis = {
      gridIndex: 1,
      max: 0,
      splitNumber: 4,
      minInterval: 0.02,
      name: 'Drawdown',
      nameLocation: 'middle',
      nameRotate: 90,
      nameGap: 40,
      nameTextStyle: {
        color: theme.secondaryText,
        fontFamily: theme.monoFont,
        fontSize: 11,
      },
      axisLabel: {
        color: theme.secondaryText,
        fontFamily: theme.monoFont,
        fontSize: 11,
        formatter: (value: number) => (value * 100).toFixed(1) + '%',
      },
      splitLine: { lineStyle: { color: theme.gridlineColor } },
    }

    const yAxes = showDrawdown ? [equityYAxis, drawdownYAxis] : [equityYAxis]

    // ---------------------------------------------------------------------------
    // Series
    // ---------------------------------------------------------------------------
    const equitySeries = {
      type: 'line' as const,
      name: 'Equity',
      xAxisIndex: 0,
      yAxisIndex: 0,
      data: eqValues,
      connectNulls: false, // null gap policy
      lineStyle: { color: theme.amber, width: 1.5 },
      itemStyle: { color: theme.amber },
      symbol: 'none',
      markLine:
        baseline != null
          ? {
              silent: true,
              symbol: 'none',
              label: { show: false },
              lineStyle: { type: 'dotted', color: theme.secondaryText, width: 1 },
              data: [{ yAxis: baseline }],
            }
          : undefined,
    }

    const drawdownSeries = showDrawdown
      ? [
          {
            type: 'line' as const,
            name: 'Drawdown',
            xAxisIndex: 1,
            yAxisIndex: 1,
            data: valuesOn(eqIndex, drawdown, 'value'),
            connectNulls: false, // null gap policy
            lineStyle: { color: theme.loss, width: 1 },
            itemStyle: { color: theme.loss },
            symbol: 'none',
            areaStyle: { color: theme.lossFill },
          },
        ]
      : []

    const dataZoom = [
      {
        type: 'slider' as const,
        bottom: 8,
        xAxisIndex: showDrawdown ? [0, 1] : [0],
        height: 20,
      },
      {
        type: 'inside' as const,
        xAxisIndex: showDrawdown ? [0, 1] : [0],
      },
    ]

    chart.setOption({
      animation: true,
      backgroundColor: 'transparent',
      grid: grids,
      xAxis: xAxes,
      yAxis: yAxes,
      axisPointer: {
        link: [{ xAxisIndex: 'all' }],
        type: 'cross',
        label: {
          backgroundColor: theme.axisPointer.label.backgroundColor,
          color: theme.axisPointer.label.color,
          fontFamily: theme.monoFont,
        },
      },
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'cross' },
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
            name?: string | number
            value?: number | [number, number] | null
            marker?: string
          }>

          const equityParam = items.find((p) => p.seriesName === 'Equity')
          const ddParam = items.find((p) => p.seriesName === 'Drawdown')
          const dateRaw =
            (Array.isArray(equityParam?.value) ? equityParam.value[0] : undefined) ??
            (Array.isArray(ddParam?.value) ? ddParam.value[0] : undefined) ??
            equityParam?.axisValue ??
            ddParam?.axisValue ??
            items[0]?.axisValue ??
            items[0]?.name
          const dateMs = typeof dateRaw === 'number' ? dateRaw : Number(dateRaw)
          const date = Number.isFinite(dateMs) ? fmtDate(dateMs) : String(dateRaw ?? '')
          const equityVal = Array.isArray(equityParam?.value)
            ? equityParam.value[1]
            : equityParam?.value
          const ddVal = Array.isArray(ddParam?.value) ? ddParam.value[1] : ddParam?.value
          const equity = equityParam
            ? `${equityParam.marker ?? ''}Equity: ${fmt.compactUsd(Number(equityVal))}`
            : ''
          const dd = ddParam
            ? `${ddParam.marker ?? ''}Drawdown: ${(Number(ddVal) * 100).toFixed(2)}%`
            : ''
          return [date, equity, dd].filter(Boolean).join('<br/>')
        },
      },
      dataZoom,
      series: [equitySeries, ...drawdownSeries],
    })

    const handleResize = () => chart.resize()
    globalThis.addEventListener('resize', handleResize)

    return () => {
      globalThis.removeEventListener('resize', handleResize)
      chart.dispose()
    }
  }, [equity, drawdown, baseline, theme, ctx])

  return <div ref={divRef} style={{ width: '100%', height: '100%' }} />
}

// ---------------------------------------------------------------------------
// Outer component
// ---------------------------------------------------------------------------

export function EquityCurveChart({
  equity,
  drawdown,
  baseline,
  title,
  height = 480,
  loading,
  error,
  syncGroup,
  onRetry,
}: EquityCurveChartProps) {
  const theme = useChartTheme()

  return (
    <ChartFrame
      title={title}
      height={height}
      loading={loading}
      error={error}
      syncGroup={syncGroup}
      onRetry={onRetry}
    >
      <EquityCurveChartInner
        equity={equity}
        drawdown={drawdown}
        baseline={baseline}
        theme={theme}
      />
    </ChartFrame>
  )
}
