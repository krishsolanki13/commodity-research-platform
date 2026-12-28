/**
 * RunRecordPanel: how a run was made. Every row has a value from the record or says that the
 * record does not hold it; a missing field is never replaced by a default.
 */
import { Panel } from '@/ui/Panel'
import { dec, MINUS } from '@/lib/fmt'
import { NOT_RECORDED, validCurveText } from '@/lib/evidence'
import type { components } from '@/api/schema'

type RunDetailResponse = components['schemas']['RunDetailResponse']
type CarryChain = components['schemas']['CarryChain']

interface EntryRule {
  entry_long: number
  entry_short: number
  exit: number
  source: string
}

const RULE_SOURCE: Record<string, string> = {
  default: 'defaults of the strategy',
  parameters: 'from the parameters',
  legacy_signal_threshold: 'from a stored signal threshold',
}

const DEGRADATION_TEXT: Record<string, string> = {
  cot_not_available: 'Positioning reports are missing or too few, so the signal is flat.',
  eia_not_available: 'Inventory reports are missing or too few, so the signal is flat.',
  adf_gate_closed_all_window: 'The ADF gate stayed closed on every day, so no position opened.',
  carry_no_valid_chain: 'No date had a valid futures curve, so the signal is flat.',
  spread_leg_not_available: 'A price series of the spread is missing, so the signal is flat.',
  spread_window_too_short: 'The window is too short for the spread, so the signal is flat.',
}

function level(value: number): string {
  return value === 0 ? '0' : dec(value, 2)
}

function negative(value: number): string {
  return value === 0 ? '0' : `${MINUS}${dec(value, 2)}`
}

function describeRule(rule: EntryRule): string {
  const source = RULE_SOURCE[rule.source] ?? rule.source
  return (
    `Long opens above ${level(rule.entry_long)} and closes at ${level(rule.exit)}; ` +
    `short opens below ${negative(rule.entry_short)} and closes at ${negative(rule.exit)} ` +
    `(${source})`
  )
}

/** Text of a field that is null when there was nothing to report. */
function describeOptional(value: unknown, words: Record<string, string> = {}): string {
  if (value === null) return 'none'
  return typeof value === 'string' ? (words[value] ?? value) : NOT_RECORDED
}

export function RunRecordPanel({ run }: { run: RunDetailResponse }) {
  const { params } = run
  const rule = params.entry_rule as EntryRule | null | undefined
  const chain = params.carry_chain as CarryChain | null | undefined
  const override = params.ic_gate_override

  const rows: [string, string][] = [
    ['Entry rule', rule ? describeRule(rule) : NOT_RECORDED],
    [
      'IC gate',
      typeof override !== 'boolean'
        ? NOT_RECORDED
        : override
          ? 'overridden: launched without a signal evaluation'
          : 'not overridden',
    ],
    ['Evaluation error', describeOptional(params.evaluation_error)],
    ['Degradation', describeOptional(params.degradation_reason, DEGRADATION_TEXT)],
  ]
  if (chain) rows.push(['Futures curve', validCurveText(chain)])

  return (
    <Panel title="Run Record">
      <dl className="grid grid-cols-[max-content_1fr] gap-x-6 gap-y-2 text-xs">
        {rows.map(([label, text]) => (
          <div key={label} className="contents">
            <dt className="text-text-secondary">{label}</dt>
            <dd className="font-mono text-text-primary">{text}</dd>
          </div>
        ))}
      </dl>
    </Panel>
  )
}
