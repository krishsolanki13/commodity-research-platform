/** The severity of a quality report, with one word and one colour on every screen. */
import type { components } from '@/api/schema'

export type DataHealth = components['schemas']['QCReportResponse']['data_health']

export const DATA_HEALTH: Record<DataHealth, { label: string; color: string }> = {
  ok: { label: 'Healthy', color: 'var(--ok-500)' },
  warn: { label: 'Warning', color: 'var(--warn-500)' },
  crit: { label: 'Critical', color: 'var(--crit-500)' },
  missing: { label: 'Critical', color: 'var(--crit-500)' },
}
