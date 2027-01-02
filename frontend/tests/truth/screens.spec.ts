/**
 * Every screen against values worked out from the seed files. Each case opens a screen of the
 * running application, reads what it shows, and compares it at the precision it is shown with.
 */
import { expect, test, type Page } from '@playwright/test'
import {
  chartOf,
  charts,
  drawsLine,
  drawsValues,
  open,
  rows,
  seriesOf,
  settled,
  shows,
  showsUnder,
  under,
} from './read'
import { expected, launched, type Quality, type Run } from './expected'

const NAMES: Record<string, string> = {
  gold: 'Gold',
  silver: 'Silver',
  copper: 'Copper',
  wti: 'WTI',
  brent: 'Brent',
  natural_gas: 'Natural Gas',
}
const LONG_NAMES: Record<string, string> = { ...NAMES, wti: 'WTI Crude', brent: 'Brent Crude' }
const MARKETS = Object.keys(NAMES)

const runUrl = (name: string, tab = '') => `/runs/${launched.runs[name].id}${tab && `?tab=${tab}`}`

/** The evidence of a signal: IC, its error and the words when it is inside two of them. */
async function showsIc(page: Page, quality: Quality, nth = 0) {
  await showsUnder(
    page,
    {
      IC: quality.ic,
      'RANK IC': quality.rank_ic,
      'BLOCK ICIR': quality.block_icir,
      TURNOVER: quality.turnover,
    },
    { IC: nth }
  )
  const error = page.getByText(/^\u00b1 [\d.]+/).nth(nth)
  const text = (await error.innerText()).split('\n')
  shows(text[0].replace('\u00b1 ', ''), quality.se, 'standard error of the IC')
  expect(text.length > 1, 'an IC near zero is called so').toBe(quality.near_zero)
  if (quality.near_zero) expect(text[1]).toBe('not distinguishable from zero')
}

// ---- Market ------------------------------------------------------------------

test('market overview', async ({ page }) => {
  await open(page, '/market?range=1Y')
  await showsUnder(page, {
    'ASSETS TRACKED': MARKETS.length,
    'FLAGGED ANOMALIES': expected.flags,
    'RUNS TOTAL': expected.stored_runs,
  })
  expect(await under(page, 'PRICES TO')).toBe(expected.prices_to)
  expect(await under(page, 'DATA FILES WRITTEN')).toBe(expected.written)

  const table = page.locator('table').first()
  const cells = await rows(table)
  expect(cells).toHaveLength(MARKETS.length)
  for (const [i, row] of cells.entries()) {
    const name = MARKETS.find((key) => NAMES[key] === row[0].split(' | ')[0])!
    const market = expected.markets[name]
    shows(row[1], market.last, `${name} last`)
    shows(row[2], market.return_1d, `${name} 1D`)
    shows(row[3], market.return_1w, `${name} 1W`)
    shows(row[4], market.return_1m, `${name} 1M`)
    shows(row[5], market.volatility, `${name} volatility`)
    expect(row[8]).toBe(market.last_date)

    const line = table.locator('tbody tr').nth(i)
    const flags = market.flags === 0 ? 'no flagged bars' : `${market.flags} flagged bar`
    const health = await line.locator('[role=img]').getAttribute('aria-label')
    expect(health, `${name} health`).toContain(`${market.health}: ${flags}`)

    // The small chart: the last twenty closes, scaled to the height of the cell
    const points = (await line.locator('polyline').getAttribute('points'))!.trim().split(/\s+/)
    const heights = points.map((point) => -Number(point.split(',')[1]))
    const scaled = (list: number[]) => {
      const [low, high] = [Math.min(...list), Math.max(...list)]
      return list.map((value) => (value - low) / (high - low))
    }
    const wanted = scaled(market.closes_20d)
    const far = scaled(heights).filter((height, k) => Math.abs(height - wanted[k]) > 0.01)
    expect([heights.length, far], `${name} small chart`).toEqual([20, []])
  }

  const drawn = await charts(page)
  const returns = chartOf(drawn, 'Returns')
  expect(returns.series).toHaveLength(MARKETS.length)
  for (const name of MARKETS) {
    const label = name === 'natural_gas' ? 'Nat Gas' : NAMES[name]
    drawsLine(seriesOf(returns, label), expected.markets[name].since_a_year, `${name} returns`)
  }
  const volatility = chartOf(drawn, 'Realized Vol (63d)').series[0]
  for (const [label, value] of volatility.points) {
    const name = MARKETS.find((key) => NAMES[key] === label) ?? 'natural_gas'
    expect(value).toBeCloseTo(expected.markets[name].volatility, 9)
  }
})

for (const name of MARKETS) {
  test(`asset page: ${name}`, async ({ page }) => {
    await open(page, `/market/${name}`)
    const market = expected.markets[name]
    await showsUnder(page, {
      LAST: market.last,
      '1D%': market.return_1d,
      '1W%': market.return_1w,
      '1Y%': market.return_1y,
      'VOL 63D': market.volatility,
      BARS: market.bars,
    })

    for (const label of ['EMA 20', 'EMA 50', 'SMA 200']) {
      await page.getByRole('button', { name: label }).click()
    }
    await settled(page)
    const [price, histogram] = await charts(page)
    const bars = market.bars_by_day
    const candles = price.series.find((s) => s.type === 'candlestick')!
    const volume = seriesOf(price, 'Volume')
    const dates = volume.points.map(([date]) => String(date))
    expect(dates.length).toBeGreaterThan(2900)
    const moved = dates.filter((date, i) => {
      const shown = [...(candles.raw[i] as number[]), volume.points[i][1]]
      return String(shown) !== String(bars[date])
    })
    expect(moved, 'bars that are not those of their date').toEqual([])
    for (const line of ['ema_20', 'ema_50', 'sma_200'] as const) {
      drawsLine(seriesOf(price, line), market[line], line, { thinned: true })
    }

    const { n, edges, counts, mean, median } = market.distribution
    drawsValues(histogram.series[0], counts, 'return distribution')
    for (const [i, [label]] of histogram.series[0].points.entries()) {
      shows(String(label), edges[i], `start of bin ${i}`)
    }
    const summary = await page.getByText(/daily returns\. Mean/).innerText()
    const [, days, meanText, medianText] = /^([\d,]+) .* Mean (\S+), median (\S+)\. /.exec(summary)!
    shows(days, n, 'number of returns')
    shows(meanText, mean, 'mean return')
    shows(medianText, median, 'median return')

    const byId = new Map(
      Object.entries(launched.runs).map(([key, run]) => [run.id, expected.runs[key]])
    )
    const runs = page.getByRole('grid', { name: 'Asset runs' })
    const ids = await runs
      .locator('[title]')
      .evaluateAll((cells) => cells.map((cell) => cell.getAttribute('title') ?? ''))
    for (const [i, row] of (await rows(runs)).entries()) {
      const run = byId.get(ids[i])
      if (!run) continue // a run of the portfolio or the sweep, see the run explorer
      shows(row[2], run.sharpe, 'Sharpe ratio of a run')
      shows(row[3], run.max_drawdown, 'drawdown of a run')
    }

    const curve = expected.curves[name]
    if (curve)
      await expect(page.getByLabel(/term structure regime/)).toHaveText(
        new RegExp(curve.regime_2, 'i')
      )
  })
}

// ---- Research ----------------------------------------------------------------

for (const strategy of ['momentum', 'wti_brent_spread', 'carry']) {
  test(`research: ${strategy}`, async ({ page }) => {
    const quality = expected.research[strategy]
    await open(page, `/research?asset=wti&strategy=${strategy}`)
    await page.getByRole('button', { name: 'Evaluate signal', exact: true }).click()
    await expect(page.getByText('SIGNAL BARS')).toBeVisible({ timeout: 60_000 })
    await settled(page)
    await showsIc(page, quality)
    await showsUnder(page, { 'SIGNAL BARS': quality.signal_bars })
    const curves =
      strategy === 'carry' ? `; valid curve on ${quality.valid_dates} of ${quality.bars} dates` : ''
    await expect(
      page.getByText(`Evaluated on ${quality.first} to ${quality.last}${curves}`, { exact: true })
    ).toBeVisible()

    const drawn = await charts(page)
    const signal = seriesOf(chartOf(drawn, `Signal \u2014 wti \u00b7 ${strategy}`), 'Signal')
    drawsLine(signal, quality.line, 'signal', { thinned: true })
    drawsValues(chartOf(drawn, 'IC Decay').series[0], quality.decay, 'IC decay')
    drawsLine(chartOf(drawn, 'Rolling IC').series[0], quality.rolling_ic, 'rolling IC')

    const curve = expected.curves.wti
    const chip = (await page.getByLabel('wti term structure regime').innerText()).split('\n')
    shows(
      chip.find((part) => part.includes('/yr'))!,
      curve.slope_2,
      'slope of two contracts'
    )
    expect(chip.at(-1)).toBe(`first two contracts, on ${curve.date}`)

    if (quality.unit_root) {
      const table = await rows(page.getByRole('table', { name: 'ADF test by period' }))
      expect(table).toHaveLength(quality.unit_root.length)
      for (const [i, [label, from, to, n, tau, p]] of quality.unit_root.entries()) {
        expect(table[i].slice(0, 3)).toEqual([label, from, to])
        shows(table[i][3], n, `${label}: days`)
        shows(table[i][4], tau, `${label}: tau`)
        shows(table[i][5], p, `${label}: p`)
      }
    }

    // The same evaluation on the screen that launches a backtest
    const builder = page.getByRole('button', { name: /^Configure backtest/ })
    if (await builder.isDisabled()) return // the gate is closed for an IC under 0.02
    await builder.click()
    await expect(page.getByRole('heading', { name: 'Strategy Builder' })).toBeVisible()
    await settled(page)
    await showsIc(page, quality)
  })
}

// ---- Runs --------------------------------------------------------------------

test('run explorer', async ({ page }) => {
  await open(page, '/runs')
  const all: Run[] = [
    ...Object.values(expected.runs),
    ...Object.values(expected.portfolio.assets),
    ...expected.sweep.filter((row) => !row.failed),
  ]
  const table = await rows(page.locator('table').first())
  expect(table).toHaveLength(all.length)
  const left = [...all]
  for (const row of table) {
    const [, id, status, asset, strategy, ...values] = row
    const at = left.findIndex(
      (run) =>
        run.asset.toUpperCase() === asset &&
        run.strategy === strategy &&
        run.from === values[6] &&
        String(run.trades.n) === values[5] &&
        Math.abs(run.sharpe - Number(values[0])) < 0.006
    )
    expect(at, `a run with the values ${row.join(' / ')}`).toBeGreaterThanOrEqual(0)
    const [run] = left.splice(at, 1)
    expect(status).toBe('complete')
    shows(values[1], run.max_drawdown, `${id} drawdown`)
    shows(values[2], run.total_return, `${id} return`)
    shows(values[3], run.cagr, `${id} CAGR`)
    if (!run.signal) {
      expect(values[4], `${id} IC`).toBe('\u2014')
      continue
    }
    const [ic, error] = values[4].split(' | ')
    shows(ic.split(' \u00b7 ')[0], run.signal.ic, `${id} IC`)
    shows(error.replace('\u00b1 ', '').split(',')[0], run.signal.se, `${id} error of the IC`)
    expect(error.endsWith('near 0'), `${id} near zero`).toBe(run.signal.near_zero)
  }
})

for (const name of Object.keys(launched.runs)) {
  test(`run: ${name}`, async ({ page }) => {
    const run = expected.runs[name]
    await open(page, runUrl(name))
    await expect(page.getByText(`${run.from} \u2192 ${run.to}`)).toBeVisible()
    await showsUnder(page, {
      SHARPE: run.sharpe,
      SORTINO: run.sortino,
      CALMAR: run.calmar,
      'MAX DD': run.max_drawdown,
      'TOTAL RETURN': run.total_return,
      CAGR: run.cagr,
      'WIN RATE': run.win_rate,
      'PROFIT FACTOR': run.profit_factor,
      'AVG TRADE': run.trades.average_bars,
      TURNOVER: run.turnover,
      'AVG WIN': run.trades.average_win,
      'AVG LOSS': run.trades.average_loss,
      'LARGEST WIN': run.trades.largest_win,
      'LARGEST LOSS': run.trades.largest_loss,
    })
    const drawn = await charts(page)
    const history = chartOf(drawn, 'Equity Curve + Drawdown')
    drawsLine(seriesOf(history, 'Equity'), run.equity, 'equity', { thinned: true })
    drawsLine(seriesOf(history, 'Drawdown'), run.drawdown, 'drawdown', { thinned: true })
    const rolling = chartOf(drawn, 'Sharpe over 63 days and Drawdown')
    drawsLine(seriesOf(rolling, 'Sharpe (63 days)'), run.rolling_sharpe, 'Sharpe of 63 days', {
      thinned: true,
    })
    drawsLine(seriesOf(rolling, 'Drawdown'), run.drawdown, 'drawdown', { thinned: true })

    await open(page, runUrl(name, 'trades'))
    for (const side of ['all', 'long', 'short'] as const) {
      await page.getByRole('button', { name: side, exact: true }).click()
      await settled(page)
      const stats = side === 'all' ? run.trades : run.trades_by_direction[side]
      await showsUnder(page, {
        'N TRADES': stats.n,
        'AVG DURATION': stats.average_bars,
        'AVG WIN': stats.average_win,
        'AVG LOSS': stats.average_loss,
        'LARGEST WIN': stats.largest_win,
        'LARGEST LOSS': stats.largest_loss,
      })
    }
    await page.getByRole('button', { name: 'all', exact: true }).click()
    await page.getByLabel('Force-closed only').check()
    await settled(page)
    const forced = run.trade_log.filter((trade) => trade.forced)
    await showsUnder(page, { 'N TRADES': forced.length })
    await page.getByLabel('Force-closed only').uncheck()
    await settled(page)
    const table = await rows(page.locator('table').first())
    expect(table).toHaveLength(Math.min(100, run.trades.n))
    for (const [i, row] of table.entries()) {
      const trade = run.trade_log[i]
      expect(row.slice(1, 4)).toEqual([trade.direction, trade.entry_date, trade.exit_date])
      const fields = [
        'bars',
        'entry_price',
        'exit_price',
        'gross',
        'cost',
        'net',
        'return',
      ] as const
      for (const [k, field] of fields.entries()) {
        shows(row[4 + k], trade[field], `trade ${i + 1}: ${field}`)
      }
    }

    await open(page, runUrl(name, 'signal'))
    if (!run.signal) {
      await expect(page.getByText('No signal evaluation recorded')).toBeVisible()
      return
    }
    await showsIc(page, run.signal)
    await expect(
      page.getByText(`Evaluation window: ${run.signal.first} to ${run.signal.last}`)
    ).toBeVisible()
    const quality = await charts(page)
    drawsValues(chartOf(quality, 'IC Decay at Horizons').series[0], run.signal.decay, 'IC decay')
    drawsLine(chartOf(quality, 'Rolling IC').series[0], run.signal.rolling_ic, 'rolling IC', {
      thinned: true,
    })
  })
}

/** One of the two orders is not the order of the ids, whatever their random parts are. */
for (const reversed of [false, true]) {
  test(`run comparison${reversed ? ', the other way round' : ''}`, async ({ page }) => {
    const turn = <T>(list: T[]): T[] => (reversed ? [...list].reverse() : list)
    const pair = turn(['momentum_scaled', 'momentum_slow'])
    const [first, second] = pair.map((name) => expected.runs[name])
    const both = expected.comparison
    await open(page, `/runs/compare?ids=${pair.map((name) => launched.runs[name].id).join(',')}`)
    await expect(
      page.getByText(`Aligned on ${both.bars} bars \u00b7 ${both.from} \u2192 ${both.to}`)
    ).toBeVisible()
    const fields = [
      'sharpe',
      'sortino',
      'calmar',
      'total_return',
      'cagr',
      'max_drawdown',
      'win_rate',
      'profit_factor',
    ] as const
    const table = await rows(page.locator('table').first())
    for (const [i, field] of fields.entries()) {
      const [value, difference] = table[i][2].split(' | ')
      shows(table[i][1], first[field], `${field} of the first run`)
      shows(value, second[field], `${field} of the second run`)
      shows(difference, Number(second[field]) - Number(first[field]), `difference of ${field}`)
    }
    const [chart] = await charts(page)
    expect(new Set(chart.series.map((s) => s.name)).size, 'different names').toBe(2)
    for (const [i, line] of turn(both.series).entries()) {
      drawsLine(chart.series[i], line, `run ${i + 1}`)
    }
  })
}

test('sweep explorer', async ({ page }) => {
  const complete = expected.sweep.filter((row) => !row.failed)
  const best = [...complete].sort((a, b) => b.sharpe - a.sharpe)
  for (const [direction, wanted] of Object.entries({ desc: best, asc: [...best].reverse() })) {
    await open(page, `/sweeps?sweep_id=${launched.sweep.id}&sort_by=sharpe&sort_dir=${direction}`)
    const table = await rows(page.locator('table').first())
    for (const [i, run] of wanted.entries()) {
      const { fast_period: fast, slow_period: slow } = run.parameters
      expect(table[i][0]).toBe(`fast_period=${fast}, slow_period=${slow}`)
      shows(table[i][1], run.sharpe, 'Sharpe')
      shows(table[i][2], run.max_drawdown, 'drawdown')
      shows(table[i][3], run.total_return, 'return')
      shows(table[i][4], run.trades.n, 'trades')
    }
    expect(
      table.slice(complete.length).map((row) => row.at(-1)),
      'failed runs last'
    ).toEqual(expected.sweep.filter((row) => row.failed).map(() => 'failed'))
    await expect(page.locator('tr.bg-bg-selected')).toContainText(
      `fast_period=${best[0].parameters.fast_period}, slow_period=${best[0].parameters.slow_period}`
    )
    const drawn = chartOf(await charts(page), 'Parameter Sensitivity').series[0].raw as number[][]
    const lines = complete.map((run) => [...Object.values(run.parameters), run.sharpe])
    expect(drawn).toHaveLength(lines.length)
    for (const line of lines) {
      const found = drawn.filter(
        ([fast, slow, sharpe]) =>
          fast === line[0] && slow === line[1] && Math.abs(sharpe - line[2]) < 1e-9
      )
      expect(found, `line of ${line.join(', ')}`).toHaveLength(1)
    }
  }
})

test('validation of a run', async ({ page }) => {
  test.setTimeout(300_000)
  const launch = async (mode: RegExp, button: string) => {
    await open(page, runUrl('momentum_scaled', 'validation'))
    await page.getByRole('button', { name: mode }).click()
    await page.getByRole('button', { name: button }).click()
    await expect(page.getByText(/^Valid folds:/)).toBeVisible({ timeout: 120_000 })
    await settled(page)
  }
  const { initial_capital, target_annual_vol, slippage_ticks } =
    launched.runs.momentum_scaled.request
  const traded = async () => {
    const { first, last } = expected.walk_forward
    await expect(page.getByText(`Traded as the run was, ${first} to ${last}`)).toBeVisible()
    await expect(page.getByText(`target ${Number(target_annual_vol) * 100}% a year`)).toBeVisible()
    await expect(
      page.getByText(
        `Costs: $7.50 commission and ${slippage_ticks} ticks of slippage a trade. ` +
          `Capital: $${Number(initial_capital).toLocaleString('en-US')}`
      )
    ).toBeVisible()
  }

  const walk = expected.walk_forward
  await launch(/^Walk-forward optimisation/, 'Launch Walk-Forward Validation')
  await traded()
  await expect(page.getByText(`Valid folds: ${walk.valid_folds} of 5`)).toBeVisible()
  await showsUnder(page, {
    SHARPE: walk.sharpe,
    SORTINO: walk.sortino,
    'TOTAL RETURN': walk.total_return,
    'MAX DRAWDOWN': walk.max_drawdown,
    PSR: walk.psr,
    DSR: walk.dsr,
    'DSR HURDLE': 0,
    'TRIALS COUNTED': 1,
  })
  const ratio = await page.getByText(/^Median test\/train Sharpe/).innerText()
  shows(ratio.split(': ')[1], walk.median_ratio, 'median ratio')
  const folds = await rows(page.getByRole('table', { name: 'Folds', exact: true }))
  for (const [i, fold] of walk.folds.entries()) {
    expect(folds[i].slice(1, 3)).toEqual([fold.train.join(' to '), fold.test.join(' to ')])
    const chosen = `lookback_period ${fold.chosen.lookback_period}, z_score_window 63, entry_threshold ${fold.chosen.entry_threshold}`
    expect(folds[i][3]).toContain(chosen)
    shows(folds[i][4], fold.train_sharpe, `fold ${i}: training`)
    shows(folds[i][5], fold.test_sharpe, `fold ${i}: test`)
    shows(folds[i][6], fold.ratio, `fold ${i}: ratio`)
  }
  const points = await rows(page.getByRole('table', { name: 'Grid points' }))
  expect(points.map((row) => Number(row[1]))).toEqual(walk.chosen_by)
  const drawn = await charts(page)
  const track = chartOf(drawn, 'Out-of-sample equity').series[0]
  drawsLine(track, walk.equity, 'track', { thinned: true })
  const bars = chartOf(drawn, 'Walk-Forward Folds')
  const values = (key: 'train_sharpe' | 'test_sharpe') => walk.folds.map((fold) => fold[key])
  drawsValues(seriesOf(bars, 'Train Sharpe'), values('train_sharpe'), 'training')
  drawsValues(seriesOf(bars, 'Test Sharpe'), values('test_sharpe'), 'test')

  const same = expected.unchanged
  await launch(/^Time-stability check/, 'Launch Time-Stability Check')
  await traded()
  await showsUnder(page, {
    'SHARPE, FULL PERIOD': expected.runs.momentum_scaled.sharpe,
    'RETURN, FULL PERIOD': expected.runs.momentum_scaled.total_return,
    'MEAN LATER-WINDOW SHARPE': same.mean_later_sharpe,
    'MEAN LATER-WINDOW RETURN': same.mean_later_return,
    PSR: same.psr,
    DSR: same.dsr,
    'DSR HURDLE': same.hurdle,
    'TRIALS COUNTED': same.trials,
  })
  const windows = await rows(page.getByRole('table', { name: 'Folds', exact: true }))
  for (const [i, fold] of same.folds.entries()) {
    expect(windows[i].slice(1, 3)).toEqual([fold.train.join(' to '), fold.test.join(' to ')])
    shows(windows[i][3], fold.train_sharpe, `window ${i}: earlier`)
    shows(windows[i][4], fold.test_sharpe, `window ${i}: later`)
  }
})

// ---- Portfolio ---------------------------------------------------------------

test('portfolio', async ({ page }) => {
  test.setTimeout(300_000)
  const book = expected.portfolio
  const { risk } = book
  await open(page, `/portfolio?run_id=${launched.portfolio.id}`)
  await showsUnder(page.locator('main'), {
    SHARPE: book.sharpe,
    'MAX DD': book.max_drawdown,
    'TOTAL RETURN': book.total_return,
    CAGR: book.cagr,
    'PORTFOLIO VOL': book.volatility,
    DIVERSIFICATION: risk.diversification,
    'GROSS NOTIONAL': risk.gross,
    'NET NOTIONAL': risk.net,
    PORTFOLIO: book.volatility,
    ...Object.fromEntries(
      MARKETS.map((name) => [NAMES[name].toUpperCase(), book.realized_volatility[name]])
    ),
  })
  await expect(
    page.getByText(`${book.from} \u2192 ${book.to} \u00b7 ${book.days} trading days`)
  ).toBeVisible()

  const named = (text: string) => MARKETS.find((name) => LONG_NAMES[name] === text.split(' | ')[0])!
  for (const row of await rows(page.getByRole('grid', { name: 'Asset P&L attribution' }))) {
    shows(row[1], book.pnl[named(row[0])], `${row[0]} P&L`)
    shows(row[2], book.pnl_share[named(row[0])], `${row[0]} P&L of capital`)
  }
  await page.getByText(/^Per-Asset Performance/).click()
  const assets = await rows(page.getByRole('grid', { name: 'Per-asset performance' }))
  expect(assets).toHaveLength(MARKETS.length)
  for (const row of assets) {
    const run = book.assets[named(row[0])]
    shows(row[1], run.sharpe, `${row[0]} Sharpe`)
    shows(row[2], run.max_drawdown, `${row[0]} drawdown`)
    shows(row[3], run.total_return, `${row[0]} return`)
    shows(row[4], run.win_rate, `${row[0]} win rate`)
    shows(row[5], run.trades.n, `${row[0]} trades`)
  }

  const measures = ['var_95', 'var_99', 'es_95', 'es_99'] as const
  for (const [i, row] of (
    await rows(page.getByRole('table', { name: 'Risk measures' }))
  ).entries()) {
    const loss = risk[measures[i]]
    shows(row[1], loss, `${row[0]} in dollars`)
    shows(row[2], loss / risk.capital, `${row[0]} of capital`)
    shows(row[3], loss / risk.gross_in_window, `${row[0]} of gross notional`)
  }
  for (const row of await rows(page.getByRole('table', { name: 'VaR backtest' }))) {
    const level = risk.tests[row[0].replace('%', '')]
    const fields = ['days', 'exceptions', 'expected', 'kupiec', 'independence', 'coverage'] as const
    for (const [i, field] of fields.entries()) {
      shows(row[i + 1].split(' ')[0], level[field], `${field} at ${row[0]}`)
    }
    if (row[0] === '99%') expect(row[7]).toContain(`(${level.last_250} in 250 days)`)
  }

  const [a, b, highest] = book.most_pair
  const [c, d, lowest] = book.least_pair
  const average = await page.getByText(/^Avg Correlation/).innerText()
  shows(average.split(': ')[1], book.average_correlation, 'average correlation')
  const extreme = async (label: string, pair: string, value: number) => {
    const text = await page.getByText(new RegExp(`^${label}: `)).innerText()
    const [, names, shown] = /^\w+: (.*) \((.*)\)$/.exec(text)!
    expect(names).toBe(pair)
    shows(shown, value, label)
  }
  await extreme('Most', `${a} / ${b}`, highest)
  await extreme('Least', `${c} / ${d}`, lowest)

  const drawn = await charts(page)
  const history = chartOf(drawn, 'Portfolio Equity Curve')
  drawsLine(seriesOf(history, 'Equity'), book.equity, 'equity', { thinned: true })
  drawsLine(seriesOf(history, 'Drawdown'), book.drawdown, 'drawdown', { thinned: true })
  const close = (read: number[], wanted: number[], what: string) => {
    const order = (list: number[]) => [...list].sort((x, y) => x - y)
    const far = order(read).filter(
      (v, i) => Math.abs(v - order(wanted)[i]) > 1e-7 * Math.max(1, Math.abs(v))
    )
    expect([read.length, far], what).toEqual([wanted.length, []])
  }
  const bars = (title: string) => chartOf(drawn, title).series[0].raw as number[]
  const each = (pick: (name: string) => number) => MARKETS.map(pick)
  close(
    bars('Per-Asset Sharpe Ratio'),
    each((m) => book.assets[m].sharpe),
    'Sharpe ratios'
  )
  close(
    bars('Per-Asset VaR 99% (Strategy P&L)'),
    each((m) => risk.asset_var_99[m]),
    'VaR'
  )
  close(
    bars('Vol Contribution by Asset'),
    each((m) => risk.contribution[m]),
    'contributions'
  )
  const cells = chartOf(drawn, 'Strategy Return Correlations').series[0].raw as number[][]
  close(
    cells.map((cell) => cell[2]),
    MARKETS.flatMap((m) => MARKETS.map((n) => Math.round(book.correlation[m][n] * 1000) / 1000)),
    'correlations'
  )

  for (const window of ['63', '126']) {
    await page.getByRole('button', { name: `${window}-day` }).click()
    await settled(page)
    const all = await charts(page)
    const rolling = all.find((chart) => chart.series.some((s) => s.name.includes(' / ')))!
    for (const [pair, line] of Object.entries(book.rolling_correlation[window])) {
      const label = pair
        .split('/')
        .map((name) => LONG_NAMES[name])
        .join(' / ')
      drawsLine(seriesOf(rolling, label), line, `${label}, ${window} days`, { thinned: true })
    }
  }

  await page.getByRole('button', { name: 'Compute Regime Attribution' }).click()
  const title = 'Performance by Term Structure Regime'
  await expect(page.getByText(title)).toBeVisible({ timeout: 120_000 })
  await settled(page)
  const regimes = chartOf(await charts(page), title)
  const labels = [
    ['contango', 'Contango'],
    ['backwardation', 'Backwardation'],
    ['flat', 'Flat'],
  ] as const
  for (const [key, label] of labels) {
    const figures = book.regimes[key]
    const share = figures.return == null ? null : figures.return * 100
    drawsValues(seriesOf(regimes, label), [figures.sharpe, share], `${label}: Sharpe, return`)
    shows(
      (await page.getByText(new RegExp(`^${label} \\d+%$`)).innerText()).split(' ').at(-1)!,
      figures.coverage,
      `days in ${label}`
    )
  }
  const none = await page.getByText(/^Not enough curve data \d+%$/).innerText()
  shows(none.split(' ').at(-1)!, book.regimes.none, 'days without a curve')
})

// ---- Curves ------------------------------------------------------------------

for (const name of Object.keys(expected.curves)) {
  test(`futures curve: ${name}`, async ({ page }) => {
    const curve = expected.curves[name]
    await open(page, `/intelligence?asset=${name}`)
    await page.getByRole('button', { name: 'View Curve' }).click()
    await settled(page)
    expect((await under(page, 'Regime')).toLowerCase()).toBe(curve.regime)
    await showsUnder(
      page,
      {
        'Front Price': curve.points[0].close,
        'Slope %/yr': curve.slope,
        'Roll Yield': curve.roll_yield,
        'Basis %': curve.basis_share,
      },
      {}
    )
    const [basis, share] = (await under(page, 'Basis')).split(' ')
    shows(basis, curve.basis, 'basis')
    shows(share.replace(/[()]/g, ''), curve.basis_share, 'basis of the price')
    await expect(page.getByText(`Observation date: ${curve.date}`)).toBeVisible()
    await expect(
      page.getByText(`valid curve on ${curve.history_valid} of ${curve.history_slope.length} dates`)
    ).toBeVisible()

    const table = await rows(page.getByRole('grid', { name: 'Contract inventory' }))
    expect(table).toHaveLength(curve.points.length)
    for (const [i, point] of curve.points.entries()) {
      expect([table[i][0], table[i][3]]).toEqual([point.ticker, point.data_date])
      shows(table[i][1], point.close, `${point.ticker} price`)
      shows(table[i][2], point.days, `${point.ticker} days`)
    }
    const [forward, history] = await charts(page)
    drawsValues(
      forward.series[0],
      curve.points.map((point) => point.close),
      'forward curve'
    )
    drawsLine(seriesOf(history, 'Slope %/yr'), curve.history_slope, 'slope')
    drawsLine(seriesOf(history, 'Roll Yield %/yr'), curve.history_roll_yield, 'roll yield')
  })
}

test('curve comparison', async ({ page }) => {
  const names = Object.keys(expected.curves)
  await open(page, `/intelligence/compare?assets=${names.join(',')}`)
  const table = await rows(page.getByRole('grid', { name: 'Regime comparison table' }))
  const [chart] = await charts(page)
  for (const [i, name] of names.entries()) {
    const curve = expected.curves[name]
    expect(table[i][0]).toBe(`${LONG_NAMES[name]} | ${name} on ${curve.date}`)
    expect(table[i][1].toLowerCase()).toBe(curve.regime_4)
    shows(table[i][2], curve.points[0].close, `${name} front price`)
    shows(table[i][3], curve.slope_4, `${name} slope of four contracts`)
    shows(table[i][4], curve.roll_yield, `${name} roll yield`)
    const drawn = seriesOf(chart, LONG_NAMES[name])
    drawsValues(drawn, curve.against_front.slice(0, 4), `${name} against the front`)
    const days = curve.points.slice(0, 4).map((point) => point.days)
    expect(drawn.points.map(([x]) => x)).toEqual(days)
  }
})

for (const name of Object.keys(expected.components)) {
  test(`curve components: ${name}`, async ({ page }) => {
    const parts = expected.components[name]
    await open(page, `/intelligence/pca?asset=${name}`)
    await page.getByRole('button', { name: 'View PCA' }).click()
    await settled(page)
    const names = parts.names.map((label, i) => `PC${i + 1} ${label}`)
    await expect(
      page.getByText(
        `${names.join(', ')}. PCA of daily log changes, within contract, ` +
          `${parts.days} days from ${parts.from} to ${parts.to}`
      )
    ).toBeVisible()
    const drawn = await charts(page)
    const scree = chartOf(drawn, 'Explained Variance (Scree)')
    drawsValues(seriesOf(scree, 'Explained Variance'), parts.explained, 'explained variance')
    drawsValues(seriesOf(scree, 'Cumulative'), parts.cumulative, 'cumulative variance')
    const loadings = chartOf(drawn, 'PC Loadings by Contract Position')
    const factors = chartOf(drawn, 'PC Factor Values Over Time')
    for (const [i, label] of names.entries()) {
      drawsValues(seriesOf(loadings, label), parts.loadings[i], `loadings of ${label}`)
      drawsLine(seriesOf(factors, label), parts.factors[i], label)
    }
  })
}

// ---- Data --------------------------------------------------------------------

for (const name of MARKETS) {
  test(`data manager: ${name}`, async ({ page }) => {
    const market = expected.markets[name]
    await open(page, `/system/data?asset=${name}`)
    await expect(page.getByText(market.health, { exact: true })).toBeVisible()
    const bars = Number(market.bars).toLocaleString('en-US')
    await expect(
      page.getByText(`${bars} bars \u00b7 ${market.first_date} \u2192 ${market.last_date}`)
    ).toBeVisible()
    await showsUnder(page, {
      'DUPLICATE DATES': market.duplicates,
      'HIGH UNDER LOW': market.high_under_low,
      'MOVES OVER 15% A DAY': market.jumps,
      'CLOSE OUTSIDE RANGE': market.outside,
      'ZERO VOLUME DAYS': market.zero_volume,
    })

    for (const source of ['cot', 'eia'] as const) {
      const table = await rows(
        page.getByRole('table', { name: `${source.toUpperCase()} coverage` })
      )
      const reports = expected[source]
      expect(table).toHaveLength(Object.keys(reports).length)
      for (const row of table) {
        const asset = MARKETS.find((key) => LONG_NAMES[key] === row[0].split(' | ')[0])!
        const { rows: count, first, last, effective } = reports[asset]!
        expect(row.slice(2)).toEqual([String(count), first, last, effective])
      }
    }
    const drawn = await charts(page)
    const positioning = chartOf(drawn, 'COT Net Speculative Positioning')
    const [net, rank] = expected.cot[name].series
    drawsLine(seriesOf(positioning, 'Net Speculative'), net, 'net positions')
    drawsLine(seriesOf(positioning, 'Pct Rank'), rank, 'rank')
    const inventory = expected.eia[name]
    if (!inventory) return
    const surprise = chartOf(drawn, 'EIA Inventory Surprise (z-score)').series[0]
    drawsLine(surprise, inventory.series[0], 'inventory surprise')
  })
}
