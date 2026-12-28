import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeAll, describe, test, expect, vi } from 'vitest'
import { ParamForm } from '@/components/inputs/ParamForm'
import { strategyCatalogFixture } from '../../mocks/fixtures/strategies'
import type { components } from '@/api/schema'

type ParamSpec = components['schemas']['ParamSpec']

const emaCrossoverSchema: ParamSpec[] = [
  {
    name: 'fast_period',
    kind: 'int',
    default: 50,
    min: 5,
    max: 100,
    description: 'Fast EMA period',
    unit: 'bars',
  },
  {
    name: 'slow_period',
    kind: 'int',
    default: 200,
    min: 50,
    max: 500,
    description: 'Slow EMA period',
    unit: 'bars',
  },
]

const mixedSchema: ParamSpec[] = [
  {
    name: 'fast_period',
    kind: 'int',
    default: 50,
    min: 5,
    max: 100,
    description: 'Fast EMA period',
    unit: 'bars',
  },
  {
    name: 'signal_threshold',
    kind: 'float',
    default: 0.0,
    min: -1.0,
    max: 1.0,
    description: 'Signal threshold',
  },
  {
    name: 'use_filter',
    kind: 'bool',
    default: false,
    description: 'Apply filter',
  },
]

const spreadStrategy = strategyCatalogFixture.strategies.find((s) => s.name === 'wti_brent_spread')!

const defaultValues = { fast_period: 50, slow_period: 200 }
const mixedValues = { fast_period: 50, signal_threshold: 0.0, use_filter: false }

describe('ParamForm', () => {
  beforeAll(() => {
    // Radix Select scrolls the open list; jsdom has no layout
    Element.prototype.scrollIntoView = vi.fn()
    Element.prototype.hasPointerCapture = vi.fn(() => false)
  })

  test('renders correct field types for int/float/bool params', () => {
    render(<ParamForm schema={mixedSchema} values={mixedValues} onChange={vi.fn()} />)
    expect(screen.getByText('fast_period')).toBeInTheDocument()
    expect(screen.getByText('signal_threshold')).toBeInTheDocument()
    expect(screen.getByText('use_filter')).toBeInTheDocument()

    const numberInputs = screen.getAllByRole('spinbutton')
    expect(numberInputs).toHaveLength(2) // int + float
    expect(screen.getByRole('switch')).toBeInTheDocument() // bool → Switch
  })

  test('onChange called when valid value entered', async () => {
    const onChange = vi.fn()
    render(<ParamForm schema={emaCrossoverSchema} values={defaultValues} onChange={onChange} />)

    const fastInput = screen.getAllByRole('spinbutton')[0]
    await userEvent.clear(fastInput)
    await userEvent.type(fastInput, '75')
    await userEvent.tab()

    await waitFor(() => {
      expect(onChange).toHaveBeenCalledWith({ fast_period: 75, slow_period: 200 })
    })
  })

  test('validation error shown for out-of-range value', async () => {
    render(<ParamForm schema={emaCrossoverSchema} values={defaultValues} onChange={vi.fn()} />)

    const fastInput = screen.getAllByRole('spinbutton')[0]
    await userEvent.clear(fastInput)
    await userEvent.type(fastInput, '1')
    await userEvent.tab()

    await waitFor(() => {
      expect(screen.getByText(/greater than or equal to 5/i)).toBeInTheDocument()
    })
  })

  test('reset button restores field to default value', async () => {
    render(<ParamForm schema={emaCrossoverSchema} values={defaultValues} onChange={vi.fn()} />)

    const fastInput = screen.getAllByRole('spinbutton')[0]
    await userEvent.clear(fastInput)
    await userEvent.type(fastInput, '75')
    expect(fastInput).toHaveValue(75)

    await userEvent.click(screen.getByRole('button', { name: 'Reset fast_period to default' }))
    expect(fastInput).toHaveValue(50)
  })

  // Input: a catalog parameter with choices; before, it was a free text field
  test('a parameter with choices is a select with exactly those options', async () => {
    const onChange = vi.fn()
    render(
      <ParamForm
        schema={spreadStrategy.params_schema}
        values={spreadStrategy.default_params}
        onChange={onChange}
      />
    )
    const gate = screen.getByRole('combobox', { name: /ADF on the 1:1 spread/i })
    expect(gate).toHaveAttribute('id', 'gate')
    expect(gate).toHaveTextContent('expanding')

    gate.focus()
    await userEvent.keyboard('{Enter}')
    expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual(['expanding', 'none'])

    await userEvent.click(screen.getByRole('option', { name: 'none' }))
    await waitFor(() =>
      expect(onChange).toHaveBeenCalledWith({ ...spreadStrategy.default_params, gate: 'none' })
    )
  })

  // Input: a link from before a parameter existed; without the default the form stays invalid
  // and reports no edit at all
  test('a missing parameter takes its default and an unknown one is dropped', async () => {
    const onChange = vi.fn()
    render(
      <ParamForm
        schema={emaCrossoverSchema}
        values={{ fast_period: 20, signal_threshold: 0.5 }}
        onChange={onChange}
      />
    )
    expect(screen.getAllByRole('spinbutton')[1]).toHaveValue(200)
    await waitFor(() =>
      expect(onChange).toHaveBeenCalledWith({ fast_period: 20, slow_period: 200 })
    )
  })

  // Input: values for the next strategy while the form still holds the previous one
  test('a change of strategy never reports the parameters of the previous one', async () => {
    const onChange = vi.fn()
    const { rerender } = render(
      <ParamForm schema={emaCrossoverSchema} values={defaultValues} onChange={onChange} />
    )
    rerender(
      <ParamForm
        schema={spreadStrategy.params_schema}
        values={spreadStrategy.default_params}
        onChange={onChange}
      />
    )
    await waitFor(() => expect(screen.getByRole('combobox')).toHaveTextContent('expanding'))
    expect(onChange).not.toHaveBeenCalled()
  })

  // Input: the parent sets fast_period from 50 to 20; before, the form answered with its old 50
  test('values set from outside are shown and not overwritten', async () => {
    const onChange = vi.fn()
    const { rerender } = render(
      <ParamForm schema={emaCrossoverSchema} values={defaultValues} onChange={onChange} />
    )
    const fast = screen.getAllByRole('spinbutton')[0]
    await userEvent.click(fast)
    await userEvent.tab()
    rerender(
      <ParamForm
        schema={emaCrossoverSchema}
        values={{ ...defaultValues, fast_period: 20 }}
        onChange={onChange}
      />
    )
    await waitFor(() => expect(fast).toHaveValue(20))
    expect(onChange).not.toHaveBeenCalled()
  })

  // Input: the catalog has not loaded yet
  test('an empty schema reports nothing', () => {
    const onChange = vi.fn()
    render(<ParamForm schema={[]} values={defaultValues} onChange={onChange} />)
    expect(onChange).not.toHaveBeenCalled()
  })
})
