// @vitest-environment node
import { createRequire } from 'node:module'
import { describe, expect, it } from 'vitest'

/** The part of ESLint used here. The package comes without types. */
interface Linter {
  calculateConfigForFile(path: string): Promise<{ parser: string; rules: Record<string, unknown> }>
  lintText(
    code: string,
    options: { filePath: string }
  ): Promise<{ messages: { message: string }[] }[]>
}
type LinterClass = new (options?: Record<string, unknown>) => Linter

const { ESLint } = createRequire(import.meta.url)('eslint') as { ESLint: LinterClass }
const RULE = 'no-restricted-syntax'

/** What the rule says about code at a path, with the configuration that the project has there. */
async function findings(code: string, filePath = 'src/features/market/Planted.ts') {
  const project = await new ESLint().calculateConfigForFile(filePath)
  const eslint = new ESLint({
    useEslintrc: false,
    overrideConfig: {
      root: true,
      parser: project.parser,
      parserOptions: { ecmaVersion: 2022, sourceType: 'module' },
      rules: { [RULE]: project.rules[RULE] },
    },
  })
  const [result] = await eslint.lintText(code, { filePath })
  return result.messages.map((m) => m.message)
}

const PLANTED = {
  'mean of the P&L': 'export const mean = (x: number[]) => x.reduce((a, b) => a + b, 0) / x.length',
  'log return': 'export const r = (a: number, b: number) => Math.log(b / a)',
  volatility: 'export const vol = (variance: number) => Math.sqrt(variance * 252)',
  variance: 'export const sq = (x: number) => x ** 2',
  'close a year back': 'export const before = (x: number[]) => x[x.length - 253]',
  'return as a difference': 'export const r = (a: number, b: number) => (b - a) / a',
  'return as a quotient': 'export const r = (a: number, b: number) => b / a - 1',
  'largest loss': 'export const worst = (x: number[]) => Math.min(...x)',
}

describe('the rule against statistics in the browser', () => {
  it.each(Object.entries(PLANTED))('finds a planted %s', async (_name, code) => {
    expect(await findings(code)).toHaveLength(1)
    expect(await findings(code, 'src/screens/market/Planted.ts')).toHaveLength(1)
  })

  it('lets a screen read, label and format values', async () => {
    const code = [
      'export const last = (x: number[]) => x[x.length - 1]',
      'export const label = (v: number) => `${(v * 100).toFixed(2)}%`',
      'export const pages = (total: number, size: number) => Math.ceil(total / size)',
    ].join('\n')
    expect(await findings(code)).toEqual([])
  })

  it('still finds a raw colour', async () => {
    expect(await findings("export const red = '#E05D5D'")).toHaveLength(1)
  })
})
