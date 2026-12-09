import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { DeckSummary } from '../api/types'
import { DeckPicker } from './DeckPicker'

const deck = (id: string, name: string, category: string | null, extra: Partial<DeckSummary> = {}): DeckSummary => ({
  id,
  name,
  category,
  is_builtin: true,
  is_public: true,
  owner_id: null,
  is_owner: false,
  is_default: category === 'core',
  black_count: 10,
  white_count: 40,
  ...extra,
})

const decks = [
  deck('base', 'Base Set', 'core'),
  deck('first', 'First Expansion', 'core'),
  deck('xmas', '2012 Holiday Pack', 'holiday'),
  deck('xmas2', 'Seasons Greetings Pack', 'holiday'),
  deck('mine', 'Office jokes', null, { is_builtin: false, is_owner: true, owner_id: 'u1' }),
]

function setup(selected = ['base', 'first']) {
  const onChange = vi.fn()
  render(<DeckPicker decks={decks} selected={selected} onChange={onChange} players={3} />)
  fireEvent.click(screen.getByRole('button', { name: /Decks/ }))
  return onChange
}

afterEach(cleanup)

describe('DeckPicker', () => {
  it('shows packs in folding groups with only core and own decks open', () => {
    setup()
    expect(screen.getByRole('button', { name: /Core game/ })).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('button', { name: /Holidays/ })).toHaveAttribute('aria-expanded', 'false')
    expect(screen.getByText('Base Set')).toBeInTheDocument()
    expect(screen.getByText('Office jokes')).toBeInTheDocument()
    expect(screen.queryByText('2012 Holiday Pack')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Holidays/ }))
    expect(screen.getByText('2012 Holiday Pack')).toBeInTheDocument()
  })

  it('ticks a whole group at once', () => {
    const onChange = setup()
    fireEvent.click(screen.getByRole('checkbox', { name: 'All of Holidays' }))
    expect(onChange).toHaveBeenCalledWith(['base', 'first', 'xmas', 'xmas2'])
  })

  it('unticks a fully chosen group', () => {
    const onChange = setup(['base', 'first', 'xmas'])
    fireEvent.click(screen.getByRole('checkbox', { name: 'All of Core game' }))
    expect(onChange).toHaveBeenCalledWith(['xmas'])
  })

  it('shows unofficial packs in their own section', () => {
    const onChange = vi.fn()
    render(
      <DeckPicker
        decks={[...decks, deck('evil', 'Evil Party Game', 'fan-party')]}
        selected={['base']}
        onChange={onChange}
        players={3}
      />,
    )
    fireEvent.click(screen.getByRole('button', { name: /Decks/ }))
    expect(screen.getByRole('heading', { name: 'Official packs' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Other games' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Party games/ }))
    expect(screen.getByText('Evil Party Game')).toBeInTheDocument()
  })

  it('finds packs by name across folded groups', () => {
    setup()
    fireEvent.change(screen.getByRole('searchbox', { name: 'Find a pack' }), { target: { value: 'season' } })
    expect(screen.getByText('Seasons Greetings Pack')).toBeInTheDocument()
    expect(screen.queryByText('Base Set')).not.toBeInTheDocument()
    fireEvent.change(screen.getByRole('searchbox', { name: 'Find a pack' }), { target: { value: 'zzz' } })
    expect(screen.getByText(/No pack matches/)).toBeInTheDocument()
  })
})
