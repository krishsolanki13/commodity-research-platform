/** Yearly volatility each asset aims for when positions are scaled by volatility. */
export const DEFAULT_TARGET_ANNUAL_VOL = 0.01

/** 0.01 -> "1% a year per asset". */
export function describeTargetVol(value: number): string {
  return `${Number((value * 100).toFixed(4))}% a year per asset`
}
