import { RETURN_BASIS } from '@/lib/evidence'

/** What the returns of a run leave out. */
export function ReturnBasisNote() {
  return <p className="font-mono text-xs text-text-secondary">{RETURN_BASIS}</p>
}
