/**
 * ReturnHistogram — daily-return distribution chart.
 *
 * Architecture (matches PriceChart):
 *   ReturnHistogram (outer) — renders ChartFrame, calls useChartTheme()
 *   ReturnHistogramInner   — accesses ChartFrameCtx, owns the ECharts lifecycle
 *
 * The bins, their counts, the mean and the median come from the server.
 */
import { useEffect, useRef } from 'react'
import type { ECharts } from '@/lib/echarts-setup'
import { echarts } from '@/lib/echarts-setup'
import { ChartFrame, useChartFrame } from '@/components/charts/ChartFrame'
import { useChartTheme, type EChartsTheme } from '@/lib/chart-theme'
import { percent } from '@/lib/fmt'
import type { ApiClientError } from '@/api/client'
import type { components } from '@/api/schema'

type ReturnDistributionResponse = components['schemas']['ReturnDistributionResponse']

interface ReturnHistogramInnerProps {
  distribution: ReturnDistributionResponse | null
  theme: EChartsTheme
}

interface ReturnHistogramProps {
  distribution: ReturnDistributionResponse | null
  title?: string
  height?: number | string
  loading?: boolean
  error?: ApiClientError | Error | null
  syncGroup?: string
}

/** Index of the bin that holds a value, for a mark on the category axis. */
function binOf(edges: number[], value: number): number {
  const next = edges.findIndex((edge) => edge > value)
  return next === -1 ? edges.length - 2 : next - 1
}

function ReturnHistogramInner({ distribution, theme }: ReturnHistogramInnerProps) {
  const divRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<ECharts | null>(null)
  const ctx = useChartFrame()

  useEffect(() => {
    if (!divRef.current) return

    const chart = echarts.init(divRef.current, null, { renderer: 'canvas' })
    chartRef.current = chart
    ctx?.onChartReady(chart)

    if (!distribution || distribution.counts.length === 0) {
      chart.setOption({
        animation: false,
        backgroundColor: 'transparent',
        series: [],
      })
    } else {
      const { edges, counts, mean, median } = distribution
      const marks = [
        { name: 'Mean', value: mean, type: 'dashed' as const },
        { name: 'Median', value: median, type: 'dotted' as const },
      ]
        .filter((mark): mark is typeof mark & { value: number } => mark.value !== null)
        .map(({ name, value, type }) => ({
          name,
          xAxis: binOf(edges, value),
          lineStyle: { type, color: theme.amber },
        }))

      chart.setOption({
        animation: true,
        backgroundColor: 'transparent',
        grid: { top: 16, right: 8, bottom: 40, left: 48 },
        xAxis: {
          type: 'category',
          data: counts.map((_count, i) => percent(edges[i])),
          axisLabel: {
            fontSize: 10,
            hideOverlap: true,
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
          },
          splitLine: { lineStyle: { color: theme.gridlineColor } },
        },
        series: [
          {
            type: 'bar',
            data: counts.map((count, i) => ({
              value: count,
              itemStyle: {
                color: edges[i + 1] <= 0 ? `${theme.loss}66` : theme.secondaryText,
              },
            })),
            barMaxWidth: 8,
            markLine: { data: marks, symbol: 'none', label: { show: false } },
          },
        ],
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
            const { dataIndex: i, value } = (
              params as Array<{ dataIndex: number; value: number }>
            )[0]
            return `${percent(edges[i])} to ${percent(edges[i + 1])}: ${value} days`
          },
        },
      })
    }

    const handleResize = () => chart.resize()
    globalThis.addEventListener('resize', handleResize)

    return () => {
      globalThis.removeEventListener('resize', handleResize)
      chart.dispose()
    }
  }, [distribution, theme, ctx])

  return <div ref={divRef} style={{ width: '100%', height: '100%' }} />
}

export function ReturnHistogram({
  distribution,
  title,
  height = 250,
  loading,
  error,
  syncGroup,
}: ReturnHistogramProps) {
  const theme = useChartTheme()

  return (
    <ChartFrame title={title} height={height} loading={loading} error={error} syncGroup={syncGroup}>
      <ReturnHistogramInner distribution={distribution} theme={theme} />
    </ChartFrame>
  )
}
