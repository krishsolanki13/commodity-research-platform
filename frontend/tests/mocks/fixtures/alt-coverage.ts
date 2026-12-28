import type { components } from '@/api/schema'

type AltDataCoverageResponse = components['schemas']['AltDataCoverageResponse']

export const cotCoverageFixture: AltDataCoverageResponse = {
  source: 'cot',
  assets: [
    {
      asset: 'brent',
      source: 'cot',
      available: true,
      rows: 720,
      first_report_date: '2012-01-03',
      last_report_date: '2026-07-07',
      first_effective_date: '2012-01-09',
      last_effective_date: '2026-07-13',
      series_id: '06765T',
      proxy: null,
      release_verified_share: 0.42,
      message: '720 weekly COT records',
    },
    {
      asset: 'copper',
      source: 'cot',
      available: false,
      rows: 0,
      first_report_date: null,
      last_report_date: null,
      first_effective_date: null,
      last_effective_date: null,
      series_id: null,
      proxy: null,
      release_verified_share: null,
      message: "No COT data for 'copper'.",
    },
  ],
}

export const eiaCoverageFixture: AltDataCoverageResponse = {
  source: 'eia',
  assets: ['brent', 'wti'].map((asset) => ({
    asset,
    source: 'eia',
    available: true,
    rows: 860,
    first_report_date: '2010-01-01',
    last_report_date: '2026-07-03',
    first_effective_date: '2010-01-07',
    last_effective_date: '2026-07-09',
    series_id: 'WCESTUS1',
    proxy: asset === 'brent',
    release_verified_share: 0.42,
    message: '860 weekly EIA records',
  })),
}
