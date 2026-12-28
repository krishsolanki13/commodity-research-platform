/** Names of the term-structure regimes, safe for a value this version does not know. */

export const NOT_ENOUGH_CURVE_DATA = 'Not enough curve data'

/**
 * Text of a regime. A day without a valid futures curve comes as "insufficient" and a portfolio
 * without any such day as an empty string; neither is a regime.
 */
export function regimeText(regime: string): string {
  if (regime === '' || regime === 'insufficient') return NOT_ENOUGH_CURVE_DATA
  return regime[0].toUpperCase() + regime.slice(1)
}
