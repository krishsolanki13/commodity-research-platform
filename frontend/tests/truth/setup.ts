import { execFileSync } from 'node:child_process'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { TODAY } from './today'

/** Run the jobs through the API, then work out what the screens have to show. */
export default function setup() {
  const { CRP_PYTHON = 'python', TRUTH_API_PORT = '', TRUTH_ROOT = '' } = process.env
  const scripts = fileURLToPath(new URL('../../../tests/screen_truth', import.meta.url))
  const python = (script: string, ...args: string[]) =>
    execFileSync(CRP_PYTHON, [path.join(scripts, script), ...args], { stdio: 'inherit' })
  python('launch.py', `http://127.0.0.1:${TRUTH_API_PORT}`, TRUTH_ROOT)
  python('expected.py', TRUTH_ROOT, TODAY)
}
