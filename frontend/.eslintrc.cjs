const rawHexColor = {
  selector: 'Literal[value=/^#[0-9A-Fa-f]{3,8}$/]',
  message:
    'Raw hex color detected. Use CSS custom properties (var(--token-name)) via the cn() utility and Tailwind semantic classes. Hex values are only permitted in src/styles/tokens.css.',
}

// The browser draws and formats, it never calculates: every statistic comes from the API, which
// computes it from the full data. These patterns are what a statistic in the browser looks like.
const STATISTIC = 'Statistics come from the API, computed from the full data. Add the value there.'
const clientStatistics = [
  {
    selector: "CallExpression[callee.property.name='reduce']",
    message: `No sums or means over data. ${STATISTIC}`,
  },
  {
    selector:
      "MemberExpression[object.name='Math'][property.name=/^(log|log1p|log2|log10|sqrt|cbrt|hypot|exp|expm1|pow)$/]",
    message: `No returns, volatilities or ratios. ${STATISTIC}`,
  },
  {
    selector: "BinaryExpression[operator='**']",
    message: `No variances or annualised figures. ${STATISTIC}`,
  },
  {
    // closes[closes.length - 252]
    selector:
      "MemberExpression[computed=true] > BinaryExpression.property[operator='-'][left.property.name='length'][right.value>1]",
    message: `No value a fixed number of bars back. ${STATISTIC}`,
  },
  {
    // (now - before) / before
    selector:
      "BinaryExpression[operator='/'][right.type!='Literal'] > BinaryExpression.left[operator='-']",
    message: `No relative changes. ${STATISTIC}`,
  },
  {
    // now / before - 1
    selector: "BinaryExpression[operator='-'][right.value=1] > BinaryExpression.left[operator='/']",
    message: `No relative changes. ${STATISTIC}`,
  },
]

const extremes = {
  selector:
    "CallExpression[callee.object.name='Math'][callee.property.name=/^(min|max)$/] > SpreadElement",
  message: `No extremes over a list. ${STATISTIC}`,
}

module.exports = {
  root: true,
  env: { browser: true, es2022: true },
  extends: [
    'eslint:recommended',
    'plugin:@typescript-eslint/recommended-type-checked',
    'plugin:react-hooks/recommended',
  ],
  ignorePatterns: ['dist', '.eslintrc.cjs', 'src/api/schema.d.ts'],
  parser: '@typescript-eslint/parser',
  parserOptions: {
    ecmaVersion: 'latest',
    sourceType: 'module',
    project: ['./tsconfig.json'],
    tsconfigRootDir: __dirname,
  },
  plugins: ['@typescript-eslint'],
  rules: {
    'no-restricted-syntax': ['error', rawHexColor],
    'no-restricted-properties': [
      'error',
      {
        object: 'style',
        property: 'color',
        message: 'Use className with Tailwind token classes instead of inline style.color.',
      },
    ],
    '@typescript-eslint/no-unused-vars': ['error', { argsIgnorePattern: '^_' }],
    '@typescript-eslint/no-explicit-any': 'error',
  },
  overrides: [
    {
      files: [
        'src/features/**/*.{ts,tsx}',
        'src/screens/**/*.{ts,tsx}',
        'src/components/data/**/*.{ts,tsx}',
      ],
      // The grid adds up the widths of its columns
      excludedFiles: ['src/components/data/DataGrid.tsx'],
      rules: {
        'no-restricted-syntax': ['error', rawHexColor, ...clientStatistics, extremes],
      },
    },
    {
      // ECharts requires concrete hex via resolveCssVar() fallbacks (TDR-012).
      // Hex literals elsewhere remain banned; tokens.css is the design-token source.
      // A chart may look for the ends of its own axis.
      files: ['src/components/charts/**/*.{ts,tsx}'],
      rules: {
        'no-restricted-syntax': ['error', ...clientStatistics],
      },
    },
  ],
}
