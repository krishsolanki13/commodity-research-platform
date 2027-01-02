import { existsSync, mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig, devices } from '@playwright/test'

/**
 * The screen truth test. Every number that a screen shows is compared with a value worked out from
 * the seed files by tests/screen_truth/expected.py, which shares no code with the platform.
 *
 * It starts an API and a web server of its own, on ports of their own, over a data folder that it
 * writes. It never touches the data of the checkout or a server that is already running.
 *
 *   TRUTH_ROOT     an empty folder for the store; a new temporary folder without it
 *   CRP_PYTHON     the Python of the project; .venv of the repository without it
 *   TRUTH_BROWSER  a Chromium to use instead of the one Playwright installed
 */
const FRONTEND = fileURLToPath(new URL('../..', import.meta.url))
const REPOSITORY = path.resolve(FRONTEND, '..')

function projectPython(): string {
  const installed = [
    path.join(REPOSITORY, '.venv', 'Scripts', 'python.exe'),
    path.join(REPOSITORY, '.venv', 'bin', 'python'),
  ]
  return installed.find((file) => existsSync(file)) ?? 'python'
}

// The workers read this file again and have to find the folder of the first read
process.env.TRUTH_ROOT ??= mkdtempSync(path.join(tmpdir(), 'screen-truth-'))
process.env.CRP_PYTHON ??= projectPython()
process.env.TRUTH_API_PORT ??= '8010'
process.env.TRUTH_WEB_PORT ??= '5183'

const { CRP_PYTHON, TRUTH_API_PORT, TRUTH_BROWSER, TRUTH_ROOT, TRUTH_WEB_PORT } = process.env

export default defineConfig({
  testDir: '.',
  globalSetup: './setup.ts',
  outputDir: path.join(TRUTH_ROOT, 'failures'),
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 120_000,
  reporter: [['list']],
  use: {
    ...devices['Desktop Chrome'],
    viewport: { width: 1440, height: 2400 },
    baseURL: `http://localhost:${TRUTH_WEB_PORT}`,
    screenshot: 'only-on-failure',
    actionTimeout: 10_000,
    launchOptions: TRUTH_BROWSER ? { executablePath: TRUTH_BROWSER } : {},
  },
  webServer: [
    {
      command: `"${CRP_PYTHON}" tests/screen_truth/serve.py "${TRUTH_ROOT}" ${TRUTH_API_PORT}`,
      cwd: REPOSITORY,
      url: `http://127.0.0.1:${TRUTH_API_PORT}/api/health`,
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      command: 'npx vite --config tests/truth/vite.config.mjs',
      cwd: FRONTEND,
      url: `http://localhost:${TRUTH_WEB_PORT}`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
  ],
})
