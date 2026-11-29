import { cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useRoomStore } from '../stores/roomStore'
import GameOverView from './GameOverView'

vi.mock('../api/endpoints', () => ({ decksApi: { usable: () => Promise.resolve([]) } }))

const players = ['u1', 'u2', 'u3'].map((id, i) => ({
  player_id: id, display_name: `p${i + 1}`, join_order: i + 1, score: 0, is_connected: true,
}))

function show(gameId: string, winners: string[], summary: Record<string, unknown> = {}) {
  useRoomStore.setState({
    room: { id: 'r', code: 'C', host_id: 'u1', room_kind: 'private', status: 'finished', max_players: 6,
      winning_score: 3, round_timer_seconds: 90, decks: [], matchmaking_fill_expires_at: null },
    players,
    game: { game_id: gameId, status: 'over', version: 9, players: [], timers: {}, result: null, view: {} },
    gameOver: { winners, summary },
  })
  render(<MemoryRouter><GameOverView meId="u1" /></MemoryRouter>)
}

describe('GameOverView', () => {
  beforeEach(() => {
    cleanup()
    useRoomStore.getState().disconnect()
  })

  it("uses the game's own heading when it has one", () => {
    show('cah', ['u2'], { winner_player_id: 'u2', reason: 'winning_score_reached' })
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('p2 wins!')
  })

  it('names a winning team for games without their own heading', () => {
    show('some_future_game', ['u2', 'u3'])
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('p2 & p3 win!')
  })

  it('explains a game that ended for lack of players', () => {
    show('some_future_game', [], { reason: 'not_enough_players' })
    expect(screen.getByRole('heading', { level: 1 }).textContent).toContain('Not enough players')
  })
})
