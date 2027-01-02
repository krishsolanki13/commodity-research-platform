import { render, screen } from '@testing-library/react'
import { describe, test, expect } from 'vitest'
import { ICBandBadge } from '@/components/data/ICBandBadge'

describe('ICBandBadge', () => {
  test('ic=0.061 renders strong band label', () => {
    render(<ICBandBadge ic={0.061} />)
    expect(screen.getByText(/strong/)).toBeInTheDocument()
  })

  test('ic=0.0123 renders noise band — Gold EMA 50/200 real value', () => {
    render(<ICBandBadge ic={0.0123} />)
    expect(screen.getByText(/noise/)).toBeInTheDocument()
  })

  test('ic=null renders em-dash in noise band', () => {
    render(<ICBandBadge ic={null} />)
    expect(screen.getByText(/—/)).toBeInTheDocument()
  })

  // Input: ICs of 0.024 and 0.040 on 4,058 bars, standard error 0.0157. Before, 0.024 was shown as
  // a weak signal and nothing said that noise gives as much.
  test('says when an IC is not distinguishable from zero', () => {
    const { rerender } = render(<ICBandBadge ic={0.024} se={0.0157} />)
    expect(screen.getByTitle('IC not distinguishable from zero')).toBeInTheDocument()
    expect(screen.getByText(/\u00b1 0\.016/)).toBeInTheDocument()
    rerender(<ICBandBadge ic={0.04} se={0.0157} />)
    expect(screen.queryByTitle(/not distinguishable/)).not.toBeInTheDocument()
    expect(screen.getByText(/\u00b1 0\.016/)).toBeInTheDocument()
  })
})
