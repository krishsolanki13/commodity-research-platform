/** Reading the numbers that a screen shows, and comparing them at the precision it shows. */
import { expect, type Locator, type Page, type Request } from '@playwright/test'
import type { Point } from './expected'
import { TODAY } from './today'

type Maybe = number | null | undefined

// ---- Opening a screen --------------------------------------------------------

const QUIET_MS = 250
const waiting = new WeakMap<Page, Set<Request>>()

/** The requests to the API of a page that have no answer yet. */
function unanswered(page: Page): Set<Request> {
  let open = waiting.get(page)
  if (!open) {
    open = new Set()
    waiting.set(page, open)
    const requests = open
    page.on('request', (r) => r.url().includes('/api/') && requests.add(r))
    page.on('requestfinished', (r) => requests.delete(r))
    page.on('requestfailed', (r) => requests.delete(r))
  }
  return open
}

const ELSEWHERE = /^https?:\/\/(?!localhost[:/]|127\.0\.0\.1[:/])/

export async function open(page: Page, url: string) {
  unanswered(page)
  // The fonts of the page come from the web. The test needs no connection
  await page.route(ELSEWHERE, (route) => route.abort())
  await page.clock.setFixedTime(new Date(`${TODAY}T09:00:00Z`))
  await page.goto(url)
  await settled(page)
}

/** Wait until every request has its answer, no new one follows and no placeholder is left. */
export async function settled(page: Page) {
  const requests = unanswered(page)
  await page.waitForLoadState('networkidle')
  for (let quiet = 0; quiet < QUIET_MS; quiet = requests.size === 0 ? quiet + 50 : 0) {
    await new Promise((done) => setTimeout(done, 50))
  }
  await expect(page.locator('.animate-shimmer')).toHaveCount(0)
  await expect(page.getByText(/something went wrong/i)).toHaveCount(0)
}

// ---- Numbers -----------------------------------------------------------------

const NUMBER = /^([+\u2212-]?)\$?([\d,]+(?:\.(\d+))?)(%|k|M)?(?:\/yr| bars| days| barrel)?$/
const UNIT: Record<string, number> = { '%': 0.01, k: 1e3, M: 1e6 }

/** The value of a shown number and half a unit of its last digit. */
function parse(text: string): { value: number; half: number } | null {
  const shown = text.trim()
  if (shown === '\u2014' || shown === '-') return null
  const match = NUMBER.exec(shown)
  if (!match) throw new Error(`"${shown}" is not a number`)
  const [, sign, digits, decimals = '', unit = ''] = match
  const scale = UNIT[unit] ?? 1
  const size = Number(digits.replaceAll(',', '')) * scale
  return { value: sign && sign !== '+' ? -size : size, half: 0.5 * 10 ** -decimals.length * scale }
}

/** The text shows the value, rounded to as many digits as the text has. */
export function shows(text: string, value: Maybe, what: string) {
  const shown = parse(text)
  if (value == null) {
    expect(shown, `${what}: "${text}" instead of no value`).toBeNull()
    return
  }
  expect(shown, `${what}: no value instead of ${value}`).not.toBeNull()
  const { value: read, half } = shown!
  expect(Math.abs(read - value), `${what}: "${text}" instead of ${value}`).toBeLessThanOrEqual(
    half * (1 + 1e-6) + Math.abs(value) * 1e-9
  )
}

// ---- Labelled values and tables ----------------------------------------------

/** The text under a label. A label can occur more than once on a screen. */
export async function under(scope: Page | Locator, label: string, nth = 0): Promise<string> {
  const title = scope.locator('span, p').filter({ hasText: new RegExp(`^${escape(label)}$`, 'i') })
  await expect(title.nth(nth), `label ${label}`).toBeVisible()
  return title.nth(nth).evaluate((label) => {
    // The value is the next text after the label, or after the row of the label and its hint
    for (let node: Element | null = label; node; node = node.parentElement) {
      for (let next = node.nextElementSibling; next; next = next.nextElementSibling) {
        if (next.textContent?.trim()) return next.textContent.trim()
      }
    }
    return ''
  })
}

function escape(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/** Labelled values at once: { LABEL: value }. */
export async function showsUnder(
  scope: Page | Locator,
  values: Record<string, Maybe>,
  nth: Record<string, number> = {}
) {
  for (const [label, value] of Object.entries(values)) {
    shows(await under(scope, label, nth[label] ?? 0), value, label)
  }
}

/** The cells of the body of a table, one list for every row. */
export async function rows(table: Locator): Promise<string[][]> {
  await expect(table.locator('tbody tr').first()).toBeVisible()
  return table
    .locator('tbody tr')
    .evaluateAll((list) =>
      list.map((row) =>
        [...row.querySelectorAll('td')].map((cell) =>
          cell.innerText.replace(/\s*\n\s*/g, ' | ').trim()
        )
      )
    )
}

// ---- Charts ------------------------------------------------------------------

export interface DrawnSeries {
  name: string
  type: string
  /** [x, y]: a date in milliseconds, a category or a number, and what is drawn there. */
  points: [number | string, number | null][]
  /** The values as the chart holds them, for a series that is not a line of numbers. */
  raw: unknown[]
}

export interface DrawnChart {
  title: string
  series: DrawnSeries[]
}

/** What the charts of a screen hold, read from the chart library itself. */
export async function charts(scope: Page | Locator): Promise<DrawnChart[]> {
  const page = 'page' in scope ? scope.page() : scope
  await expect(scope.locator('[_echarts_instance_]').first()).toBeVisible()
  // The module that the screens use, so its registry holds their charts
  const library = await page.evaluateHandle(
    () => import(/* @vite-ignore */ `${location.origin}/src/lib/echarts-setup.ts`)
  )
  return scope.locator('[_echarts_instance_]').evaluateAll((elements, module) => {
    interface Option {
      xAxis?: { type: string; data?: (number | string)[] }[]
      series: { name?: string; type: string; xAxisIndex?: number; data?: unknown[] }[]
    }
    const { echarts } = module as {
      echarts: { getInstanceByDom: (e: Element) => { getOption: () => unknown } | undefined }
    }
    const plain = (value: unknown): unknown =>
      value !== null && typeof value === 'object' && 'value' in value ? value.value : value
    return elements.flatMap((element) => {
      const option = echarts.getInstanceByDom(element)?.getOption() as Option | undefined
      if (!option) return []
      const title = element.closest('[role=img]')?.getAttribute('aria-label') ?? ''
      const series = option.series.map(({ name = '', type, xAxisIndex = 0, data = [] }) => {
        const categories = option.xAxis?.[xAxisIndex]?.data ?? []
        const raw = data.map(plain)
        const points = raw.map((value, i): [number | string, number | null] => {
          const pair = Array.isArray(value) && value.length === 2
          const [x, y] = (pair ? value : [categories[i] ?? i, value]) as [number | string, unknown]
          return [x, typeof y === 'number' ? y : null]
        })
        return { name, type, points, raw }
      })
      return [{ title: title.replace(/ chart$/, ''), series }]
    })
  }, library)
}

export function chartOf(all: DrawnChart[], title: string): DrawnChart {
  const found = all.find((chart) => chart.title === title)
  expect(found, `chart ${title} among ${all.map((c) => c.title).join(', ')}`).toBeDefined()
  return found!
}

export function seriesOf(chart: DrawnChart, name: string): DrawnSeries {
  const found = chart.series.find((series) => series.name === name)
  expect(found, `${name} in ${chart.series.map((s) => s.name).join(', ')}`).toBeDefined()
  return found!
}

function near(a: Maybe, b: Maybe): boolean {
  if (a == null || b == null) return a == null && b == null
  return Math.abs(a - b) <= 1e-9 + 1e-7 * Math.abs(b)
}

/** A history of more than 3,000 dates is thinned to about as many for drawing. */
const THINNED = 2900

/**
 * Every drawn point has the value of its own date. The line holds all dates of the expected one,
 * or nearly 3,000 of them where the screen thins a long history for drawing.
 */
export function drawsLine(
  drawn: DrawnSeries,
  line: Point[],
  what: string,
  { thinned = false } = {}
) {
  const least = thinned ? Math.min(THINNED, line.length) : line.length
  const byDate = new Map(line)
  // A category is a date in milliseconds or an ISO date
  const points = drawn.points.map(([x, y]): Point => [typeof x === 'number' ? x : Date.parse(x), y])
  const wrong = points.filter(([date, y]) => !byDate.has(date) || !near(y, byDate.get(date)))
  const shown = wrong.slice(0, 3).map(([date, y]) => `${date}: ${y}, not ${byDate.get(date)}`)
  expect(shown, `${what}: ${wrong.length} of ${points.length} points`).toEqual([])
  expect(new Set(points.map(([date]) => date)).size, `${what}: dates`).toBeGreaterThanOrEqual(least)
  expect(points.at(-1)?.[0], `${what}: last date`).toBe(line.at(-1)?.[0])
}

/** The values of a chart without dates, in their order. */
export function drawsValues(drawn: DrawnSeries, values: Maybe[], what: string) {
  const read = drawn.points.map(([, y]) => y)
  const same = read.length === values.length && read.every((y, i) => near(y, values[i]))
  expect(same, `${what}: ${JSON.stringify(read)} instead of ${JSON.stringify(values)}`).toBe(true)
}
