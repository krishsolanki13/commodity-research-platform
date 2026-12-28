import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, it, expect, vi } from 'vitest'
import { DateScrubber } from '@/components/inputs/DateScrubber'

// 4 June has no valid curve
const DATES = ['2026-05-28', '2026-05-29', '2026-06-03', '2026-06-05']

function optionsOf(label: string): (string | null)[] {
  return [...screen.getByLabelText(label).querySelectorAll('option')].map((o) => o.textContent)
}

describe('DateScrubber', () => {
  it('renders Latest button in active state when value is null', () => {
    render(<DateScrubber value={null} onChange={vi.fn()} dates={DATES} />)
    const latestBtn = screen.getByRole('button', {
      name: /use latest available date/i,
    })
    expect(latestBtn).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByLabelText('Observation date')).toHaveValue('2026-06-05')
  })

  it('clicking Latest button calls onChange with null', async () => {
    const onChange = vi.fn()
    render(<DateScrubber value="2026-05-29" onChange={onChange} dates={DATES} />)
    await userEvent.click(screen.getByRole('button', { name: /use latest available date/i }))
    expect(onChange).toHaveBeenCalledWith(null)
  })

  // Input: valid dates 3 and 5 June; a date field would also offer the 4th
  it('offers only the given dates', () => {
    render(<DateScrubber value="2026-06-03" onChange={vi.fn()} dates={DATES} />)
    expect(optionsOf('Observation date')).toEqual(['2026-06-03', '2026-06-05'])
    expect(optionsOf('Observation month')).toEqual(['2026-06', '2026-05'])
    expect(document.querySelector('input')).toBeNull()
  })

  it('choosing a date calls onChange with the ISO string', async () => {
    const onChange = vi.fn()
    render(<DateScrubber value={null} onChange={onChange} dates={DATES} />)
    await userEvent.selectOptions(screen.getByLabelText('Observation date'), '2026-06-03')
    expect(onChange).toHaveBeenCalledWith('2026-06-03')
  })

  it('choosing a month takes its last date', async () => {
    const onChange = vi.fn()
    render(<DateScrubber value={null} onChange={onChange} dates={DATES} />)
    await userEvent.selectOptions(screen.getByLabelText('Observation month'), '2026-05')
    expect(onChange).toHaveBeenCalledWith('2026-05-29')
  })

  // Input: a link with 4 June
  it('shows a date that is no choice as not chosen', () => {
    render(<DateScrubber value="2026-06-04" onChange={vi.fn()} dates={DATES} />)
    expect(screen.getByLabelText('Observation date')).toHaveValue('')
    expect(optionsOf('Observation date')).toEqual(['choose a date', '2026-06-03', '2026-06-05'])
  })

  it('has nothing to choose without dates', () => {
    render(<DateScrubber value={null} onChange={vi.fn()} dates={[]} />)
    expect(screen.getByLabelText('Observation date')).toBeDisabled()
  })
})
