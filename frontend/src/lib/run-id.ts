/**
 * Portfolio run identifiers start with YYYYMMDD_HHMMSS_portfolio_. Newer ones carry six random
 * hex digits after the time (YYYYMMDD_HHMMSS-a1b2c3); older ones stay valid.
 */
const PORTFOLIO_PREFIX = /^(?:poll_)?\d{8}_\d{6}(?:-[0-9a-f]{6})?_portfolio_/

/** Name of a portfolio run without the launch prefix and the time. */
export function shortPortfolioName(runId: string): string {
  return (runId ?? '').replace(PORTFOLIO_PREFIX, '')
}
