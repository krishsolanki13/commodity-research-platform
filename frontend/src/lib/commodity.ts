/**
 * Shared commodity display utilities.
 * Extracted in F11 to avoid duplication between IntelligenceConfigRail
 * and CompareConfigPanel. All feature components import from here.
 */

export const COMMODITY_DISPLAY_NAMES: Record<string, string> = {
  gold: 'Gold',
  silver: 'Silver',
  copper: 'Copper',
  wti: 'WTI Crude',
  brent: 'Brent Crude',
  natural_gas: 'Natural Gas',
}

/** The markets in the order of the charts, with names short enough for an axis. */
export const CHART_MARKETS = [
  { name: 'gold', label: 'Gold' },
  { name: 'silver', label: 'Silver' },
  { name: 'copper', label: 'Copper' },
  { name: 'wti', label: 'WTI' },
  { name: 'brent', label: 'Brent' },
  { name: 'natural_gas', label: 'Nat Gas' },
] as const

export function displayName(asset: string): string {
  return COMMODITY_DISPLAY_NAMES[asset] ?? asset.charAt(0).toUpperCase() + asset.slice(1)
}
