/**
 * ValidationFoldTable: the folds of a validation report, one row each. It shows what the report
 * holds and computes no statistic of its own.
 */
import {
  invalidReason,
  parameterText,
  windowNames,
  type ValidationFold,
  type ValidationReport,
} from '@/features/runs/validationWords'
import { EM_DASH } from '@/lib/evidence'
import { dec, MINUS } from '@/lib/fmt'

function signed(value: number | null): string {
  if (value === null || !Number.isFinite(value)) return EM_DASH
  return value < 0 ? `${MINUS}${dec(-value, 2)}` : dec(value, 2)
}

/**
 * The test Sharpe as a share of the training Sharpe. It means something only when the training
 * Sharpe is above zero: two losses would otherwise divide into a good-looking number.
 */
function testShare(fold: ValidationFold): number | null {
  const share = fold.oos_is_sharpe_ratio
  if (share == null || fold.train_sharpe === null || !(fold.train_sharpe > 0)) return null
  return share
}

/** A fold that is not valid keeps its numbers but gets no verdict. */
function shareClass(share: number | null, valid: boolean): string {
  if (share === null || !valid) return 'text-text-secondary'
  if (share >= 0.8) return 'text-gain'
  if (share >= 0.5) return 'text-warn'
  return 'text-loss'
}

const HEAD = 'px-3 py-2 text-left text-xs font-medium text-text-secondary'

export function ValidationFoldTable({ report }: { report: ValidationReport }) {
  const names = windowNames(report)
  const chosen = report.mode === 'optimise'

  return (
    <div className="overflow-x-auto rounded border border-border-default">
      <table aria-label="Folds" className="w-full border-collapse text-sm">
        <thead className="bg-bg-raised">
          <tr>
            <th scope="col" className={HEAD}>
              Fold
            </th>
            <th scope="col" className={HEAD}>
              {names.train} dates
            </th>
            <th scope="col" className={HEAD}>
              {names.test} dates
            </th>
            {chosen && (
              <th scope="col" className={HEAD}>
                Chosen parameters
              </th>
            )}
            <th scope="col" className={HEAD}>
              {names.train} Sharpe
            </th>
            <th scope="col" className={HEAD}>
              {names.test} Sharpe
            </th>
            <th scope="col" className={HEAD}>
              Ratio
            </th>
            <th scope="col" className={HEAD}>
              Not valid because
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-default font-mono text-xs">
          {report.folds.map((fold) => {
            const share = testShare(fold)
            const tone = shareClass(share, fold.valid !== false)
            const { split } = fold
            return (
              <tr key={split.fold_idx}>
                <td className="px-3 py-2 text-text-primary">{split.fold_idx}</td>
                <td className="px-3 py-2 text-text-secondary">
                  {split.train_start} to {split.train_end}
                </td>
                <td className="px-3 py-2 text-text-secondary">
                  {split.test_start} to {split.test_end}
                </td>
                {chosen && (
                  <td className="px-3 py-2 text-text-primary">
                    {parameterText(fold.chosen_parameters)}
                  </td>
                )}
                <td className="px-3 py-2 text-text-primary">{signed(fold.train_sharpe)}</td>
                <td className={`px-3 py-2 ${tone}`}>{signed(fold.test_sharpe)}</td>
                <td className={`px-3 py-2 ${tone}`}>{share === null ? EM_DASH : signed(share)}</td>
                <td className="px-3 py-2 text-text-secondary">{invalidReason(fold, report)}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
