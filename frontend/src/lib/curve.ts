/** Words for a date without a valid futures curve. */
import type { components } from '@/api/schema'

type FuturesCurveResponse = components['schemas']['FuturesCurveResponse']
type ChainReason = NonNullable<FuturesCurveResponse['reason']>

const REASON_TEXT: Record<ChainReason, string> = {
  front_not_in_store: 'Prices of the front contract are missing.',
  second_not_in_store: 'Prices of the second contract are missing.',
  front_too_far: 'The front contract delivers too many months ahead.',
  front_stale: 'The front contract has no recent price.',
  second_stale: 'The second contract has no recent price.',
  non_positive_price: 'One of the first two contracts has a price of zero or less.',
}

export function chainReasonText(reason: ChainReason | null | undefined): string {
  return reason ? REASON_TEXT[reason] : 'The server gave no reason.'
}

export function hasValidChain(snapshot: FuturesCurveResponse): boolean {
  return snapshot.chain_status === 'valid'
}

/** Why there is no curve, and between which dates there are some. */
export function noCurveText(snapshot: FuturesCurveResponse): string {
  const { first_valid_date: first, last_valid_date: last } = snapshot
  const range =
    first && last ? `Valid curves lie between ${first} and ${last}.` : 'No date has a valid curve.'
  return `${chainReasonText(snapshot.reason)} ${range}`
}
