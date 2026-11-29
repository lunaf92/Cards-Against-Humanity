import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import DeckPage from './DeckPage'

const pack = {
  id: 'd1', name: 'Base Pack', language: 'en', is_builtin: true, is_public: true, owner_id: null,
  black_count: 2, white_count: 3, is_owner: false, can_edit: false, owner_name: null, share_code: null,
  copied_from_name: null, members: [],
  cards: [
    { id: 'b1', type: 'black', text: 'Why am I sticky?', pick: 1 },
    { id: 'b2', type: 'black', text: 'What ended my last relationship?', pick: 1 },
    { id: 'w1', type: 'white', text: 'A sad trombone.', pick: 1 },
    { id: 'w2', type: 'white', text: 'Glitter everywhere.', pick: 1 },
    { id: 'w3', type: 'white', text: 'A trombone solo at a funeral.', pick: 1 },
  ],
}

vi.mock('../api/endpoints', () => ({
  decksApi: { get: () => Promise.resolve(pack) },
  deckShareUrl: (c: string) => c,
}))

describe('DeckPage reading a built-in pack', () => {
  beforeEach(async () => {
    cleanup()
    render(
      <MemoryRouter initialEntries={['/decks/d1']}>
        <Routes>
          <Route path="/decks/:deckId" element={<DeckPage />} />
        </Routes>
      </MemoryRouter>,
    )
    await screen.findByText('Base Pack')
  })

  it('shows black cards first, then white on the other tab', () => {
    expect(screen.getByText('Why am I sticky?')).toBeTruthy()
    expect(screen.queryByText('Glitter everywhere.')).toBeNull()
    fireEvent.click(screen.getByRole('tab', { name: 'White (3)' }))
    expect(screen.getByText('Glitter everywhere.')).toBeTruthy()
  })

  it('filters the current tab by search text', () => {
    fireEvent.click(screen.getByRole('tab', { name: 'White (3)' }))
    fireEvent.change(screen.getByLabelText('Search cards'), { target: { value: 'TROMBONE' } })
    expect(screen.getByText('2 matches')).toBeTruthy()
    expect(screen.queryByText('Glitter everywhere.')).toBeNull()
    fireEvent.change(screen.getByLabelText('Search cards'), { target: { value: 'kazoo' } })
    expect(screen.getByText('No cards match.')).toBeTruthy()
  })

  it('has no editing tools for a built-in pack', () => {
    expect(screen.queryByText('Share this deck')).toBeNull()
    expect(screen.queryByText('Delete deck')).toBeNull()
  })
})
