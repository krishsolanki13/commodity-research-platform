/** Joining series for a chart. Two series share dates, never positions. */
import type { components } from '@/api/schema'

type ColumnarSeries = components['schemas']['ColumnarSeries']

/** Values of one column on the given dates, null where the series has no such date. */
export function valuesOn(
  dates: number[],
  series: Pick<ColumnarSeries, 'index' | 'columns'>,
  column: string
): (number | null)[] {
  const values = series.columns[column] ?? []
  const byDate = new Map(series.index.map((date, i) => [date, values[i] ?? null]))
  return dates.map((date) => byDate.get(date) ?? null)
}

/** [date, value] pairs for a time axis. */
export function datedPoints(series: ColumnarSeries, column = 'value'): [number, number | null][] {
  const values = series.columns[column] ?? []
  return series.index.map((date, i) => [date, values[i] ?? null])
}
