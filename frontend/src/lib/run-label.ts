/** Names of runs that stand side by side. */
import type { components } from '@/api/schema'

type NamedRun = Pick<components['schemas']['CompareRunSummary'], 'run_id' | 'asset' | 'strategy'>

/** The time stamp at the start of a run id, e.g. "20261231_102351-8ab821". */
function runStamp(runId: string): string {
  return runId.split('_').slice(0, 2).join('_')
}

/**
 * One name for each run: market and signal, and the time stamp of the run where two of them have
 * the same market and signal.
 */
export function runLabels(runs: NamedRun[]): Map<string, string> {
  const base = (run: NamedRun) => `${run.asset.toUpperCase()} \u00b7 ${run.strategy}`
  return new Map(
    runs.map((run) => {
      const shared = runs.some((other) => other !== run && base(other) === base(run))
      return [run.run_id, shared ? `${base(run)} \u00b7 ${runStamp(run.run_id)}` : base(run)]
    })
  )
}
