/**
 * ReturnComparisonPanel: the return of every market since the start of the range.
 *
 * The returns come from the server, each market on its own trading days. Holidays differ, so the
 * chart has a time axis and every point carries its date.
 */
import { useEffect, useMemo, useRef } from 'react'
import { useCumulativeReturns } from '@/api/hooks/useCumulativeReturns'
import { ChartFrame, useChartFrame } from '@/components/charts/ChartFrame'
import { echarts, type ECharts } from '@/lib/echarts-setup'
import { useChartTheme, type EChartsTheme } from '@/lib/chart-theme'
import { CHART_MARKETS } from '@/lib/commodity'
import type { RangePreset } from '@/lib/date-range'
import { fmt, fmtDate } from '@/lib/fmt'
import { datedPoints } from '@/lib/series'
import type { components } from '@/api/schema'

type CumulativeReturnsResponse = components['schemas']['CumulativeReturnsResponse']

interface ReturnComparisonPanelProps {
  range: RangePreset
}

interface ReturnComparisonInnerProps {
  returns: CumulativeReturnsResponse | undefined
  theme: EChartsTheme
}

function ReturnComparisonInner({ returns, theme }: ReturnComparisonInnerProps) {
  const divRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<ECharts | null>(null)
  const ctx = useChartFrame()

  const series = useMemo(
    () =>
      CHART_MARKETS.flatMap(({ name, label }, idx) => {
        const values = returns?.series[name]
        return values && values.index.length > 0
          ? [{ name: label, color: idx, data: datedPoints(values) }]
          : []
      }),
    [returns]
  )
  const isEmpty = series.length === 0

  useEffect(() => {
    if (!divRef.current || isEmpty) return

    const chart = echarts.init(divRef.current, null, { renderer: 'canvas' })
    chartRef.current = chart
    ctx?.onChartReady(chart)

    chart.setOption({
      animation: true,
      backgroundColor: 'transparent',
      grid: { top: 32, right: 16, bottom: 40, left: 56 },
      xAxis: {
        type: 'time',
        axisLabel: {
          fontSize: 10,
          hideOverlap: true,
          formatter: (v: number) => fmtDate(v),
          color: theme.secondaryText,
          fontFamily: theme.monoFont,
        },
      },
      yAxis: {
        type: 'value',
        axisLabel: {
          fontSize: 10,
          color: theme.secondaryText,
          fontFamily: theme.monoFont,
          formatter: (v: number) => fmt.percent(v),
        },
        splitLine: { lineStyle: { color: theme.gridlineColor } },
      },
      tooltip: {
        trigger: 'axis',
        backgroundColor: theme.tooltip.backgroundColor,
        borderColor: theme.tooltip.borderColor,
        textStyle: {
          color: theme.tooltip.textStyle.color,
          fontFamily: theme.monoFont,
          fontSize: 12,
        },
        formatter: (params: unknown) => {
          const items = params as Array<{
            seriesName: string
            value: [number, number | null]
            marker?: string
          }>
          const lines = items.map(({ marker, seriesName, value: [date, value] }) => {
            const shown = value === null ? '\u2014' : fmt.percent(value)
            return `${marker ?? ''}${seriesName}: ${shown} on ${fmtDate(date)}`
          })
          return lines.join('<br/>')
        },
      },
      legend: {
        top: 4,
        textStyle: {
          fontSize: 10,
          color: theme.secondaryText,
          fontFamily: theme.monoFont,
        },
      },
      series: series.map((s) => ({
        name: s.name,
        type: 'line',
        data: s.data,
        connectNulls: false,
        showSymbol: false,
        lineStyle: { width: 1.5 },
        color: theme.seriesPalette[s.color] ?? theme.amber,
      })),
    })

    const handleResize = () => chart.resize()
    globalThis.addEventListener('resize', handleResize)

    return () => {
      globalThis.removeEventListener('resize', handleResize)
      chart.dispose()
    }
  }, [series, theme, ctx, isEmpty])

  if (isEmpty) {
    return (
      <div className="flex h-full items-center justify-center text-xs text-text-secondary">
        No price data for this range.
      </div>
    )
  }

  return <div ref={divRef} style={{ width: '100%', height: '100%' }} />
}

export function ReturnComparisonPanel({ range }: ReturnComparisonPanelProps) {
  const theme = useChartTheme()
  const { data, isLoading } = useCumulativeReturns(range)

  return (
    <ChartFrame title="Returns" height={280} loading={isLoading}>
      <ReturnComparisonInner returns={data} theme={theme} />
    </ChartFrame>
  )
}
