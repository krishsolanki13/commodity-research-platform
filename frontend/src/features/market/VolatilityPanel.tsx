import { useEffect, useMemo, useRef } from 'react'
import { useAssets } from '@/api/hooks/useAssets'
import { ChartFrame, useChartFrame } from '@/components/charts/ChartFrame'
import { useChartTheme, type EChartsTheme } from '@/lib/chart-theme'
import { echarts, type ECharts } from '@/lib/echarts-setup'
import { CHART_MARKETS } from '@/lib/commodity'
import { fmt, pct } from '@/lib/fmt'
import type { components } from '@/api/schema'

type UniverseResponse = components['schemas']['UniverseResponse']

interface VolatilityInnerProps {
  universe: UniverseResponse | undefined
  theme: EChartsTheme
}

function VolatilityInner({ universe, theme }: VolatilityInnerProps) {
  const divRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<ECharts | null>(null)
  const ctx = useChartFrame()

  const barValues = useMemo(
    () =>
      // A market without a value has no bar, not a bar of 0
      CHART_MARKETS.map(({ name }) => universe?.summaries[name]?.realized_vol_63d ?? null),
    [universe]
  )

  useEffect(() => {
    if (!divRef.current) return

    const chart = echarts.init(divRef.current, null, { renderer: 'canvas' })
    chartRef.current = chart
    ctx?.onChartReady(chart)

    chart.setOption({
      animation: true,
      backgroundColor: 'transparent',
      grid: { top: 16, right: 8, bottom: 40, left: 48 },
      xAxis: {
        type: 'category',
        data: CHART_MARKETS.map(({ label }) => label),
        axisLabel: {
          fontSize: 10,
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
          formatter: (v: number) => pct(v, 0),
        },
        splitLine: { lineStyle: { color: theme.gridlineColor } },
      },
      series: [
        {
          type: 'bar',
          data: barValues,
          label: {
            show: true,
            position: 'top',
            fontSize: 10,
            color: theme.secondaryText,
            formatter: (params: { value: number }) => pct(params.value, 1),
          },
          itemStyle: {
            color: theme.secondaryText,
          },
          barMaxWidth: 32,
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
          const p = (params as Array<{ name: string; value: number | null }>)[0]
          return `${p.name}: ${p.value == null ? '\u2014' : fmt.percent(p.value, { showPlus: false })}`
        },
      },
    })

    const handleResize = () => chart.resize()
    window.addEventListener('resize', handleResize)

    return () => {
      window.removeEventListener('resize', handleResize)
      chart.dispose()
    }
  }, [barValues, theme, ctx])

  return <div ref={divRef} style={{ width: '100%', height: '100%' }} />
}

export function VolatilityPanel() {
  const { data: universe, isLoading } = useAssets()
  const theme = useChartTheme()

  return (
    <ChartFrame title="Realized Vol (63d)" height={280} loading={isLoading}>
      <VolatilityInner universe={universe} theme={theme} />
    </ChartFrame>
  )
}
