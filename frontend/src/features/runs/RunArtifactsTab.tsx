/**
 * RunArtifactsTab — provenance, run parameters, signal evaluation summary.
 */
import { useState } from 'react'
import { useRunDetail } from '@/api/hooks'
import { HintIcon } from '@/components/data/HintIcon'
import { ErrorState } from '@/components/layout/ErrorState'
import { LoadingSkeleton } from '@/components/layout/LoadingSkeleton'
import { Panel } from '@/ui/Panel'
import {
  BLOCK_ICIR_HINT,
  BLOCK_ICIR_LABEL,
  evaluatedPeriod,
  hasBlockIcir,
  NOT_RECORDED,
} from '@/lib/evidence'
import { fmt, dec, ic } from '@/lib/fmt'
import type { components } from '@/api/schema'

type RunDetailResponse = components['schemas']['RunDetailResponse']

interface RunArtifactsTabProps {
  runId: string
}

/** The packages most likely to move a number; the complete list on request. */
function PackageVersions({ run }: { run: RunDetailResponse }) {
  const [showAll, setShowAll] = useState(false)
  const all = run.provenance.package_versions
  const recordedKeys = (run.params.key_package_versions ?? {}) as Record<string, string>
  // Runs from before the short list recorded only the packages that are on it
  const key = Object.keys(recordedKeys).length > 0 ? recordedKeys : all
  const nAll = Object.keys(all).length

  return (
    <div className="flex flex-col gap-1">
      {Object.entries(showAll ? all : key).map(([pkg, ver]) => (
        <div key={pkg} className="flex gap-4 font-mono text-xs">
          <span className="text-text-secondary">{pkg}</span>
          <span className="text-text-primary">{ver}</span>
        </div>
      ))}
      {nAll > Object.keys(key).length && (
        <button
          type="button"
          onClick={() => setShowAll((v) => !v)}
          className="w-fit text-xs text-text-accent hover:underline"
        >
          {showAll ? 'Show key packages only' : `Show all ${nAll} packages`}
        </button>
      )}
    </div>
  )
}

export function RunArtifactsTab({ runId }: RunArtifactsTabProps) {
  const runQuery = useRunDetail(runId)
  const run = runQuery.data

  if (runQuery.isError) {
    return <ErrorState error={runQuery.error ?? new Error('Failed to load run')} />
  }

  return (
    <div className="flex flex-col gap-6">
      {/* Section 1 — Provenance */}
      <Panel title="Provenance">
        {runQuery.isLoading || !run ? (
          <LoadingSkeleton variant="form" />
        ) : (
          <div className="flex flex-col gap-4">
            <div className="flex items-center">
              <span className="font-mono text-text-accent">{run.provenance.git_sha}</span>
              {run.provenance.dirty_flag && (
                <span className="ml-2 text-xs text-warn">⚠ dirty working tree</span>
              )}
            </div>
            <PackageVersions run={run} />
          </div>
        )}
      </Panel>

      {/* Section 2 — Run Parameters */}
      <Panel title="Run Parameters">
        {runQuery.isLoading || !run ? (
          <LoadingSkeleton variant="form" />
        ) : (
          <pre className="max-h-96 overflow-auto rounded-sm bg-bg-raised p-4 font-mono text-xs text-text-primary">
            {JSON.stringify(run.params, null, 2)}
          </pre>
        )}
      </Panel>

      {/* Section 3 — Signal Evaluation */}
      <Panel title="Signal Evaluation">
        {runQuery.isLoading || !run ? (
          <LoadingSkeleton variant="form" />
        ) : run.signal_evaluation === null ? (
          <p className="font-mono text-xs text-text-secondary">
            No signal evaluation recorded for this run
          </p>
        ) : (
          <div className="flex flex-col gap-1 font-mono text-xs text-text-secondary">
            <span>IC: {run.signal_evaluation.ic != null ? ic(run.signal_evaluation.ic) : '—'}</span>
            <span>
              Rank IC:{' '}
              {run.signal_evaluation.rank_ic != null
                ? ic(run.signal_evaluation.rank_ic)
                : NOT_RECORDED}
            </span>
            <span className="flex items-center gap-1">
              <span>{BLOCK_ICIR_LABEL}</span>
              <HintIcon hint={BLOCK_ICIR_HINT} />
              <span>
                {!hasBlockIcir(run.signal_evaluation)
                  ? NOT_RECORDED
                  : run.signal_evaluation.icir != null
                    ? dec(run.signal_evaluation.icir, 4)
                    : '—'}
              </span>
            </span>
            <span>Window: {evaluatedPeriod(run.signal_evaluation)}</span>
            <span>Band: {run.signal_evaluation.ic_band}</span>
            <span>Evaluated: {fmt.isoDate(run.signal_evaluation.computed_at)}</span>
          </div>
        )}
      </Panel>
    </div>
  )
}
