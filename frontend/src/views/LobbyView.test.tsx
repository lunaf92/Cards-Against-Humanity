import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Player } from '../api/types'
import { useRoomStore } from '../stores/roomStore'
import LobbyView from './LobbyView'

vi.mock('../api/endpoints', () => ({
  decksApi: { usable: () => Promise.resolve([]) },
  roomsApi: { updateConfig: () => Promise.resolve() },
}))

const people: Player[] = ['u1', 'u2'].map((id, i) => ({
  player_id: id, display_name: `p${i + 1}`, join_order: i + 1, score: 0, is_connected: true,
}))
const bot: Player = { player_id: 'b1', display_name: 'Botbert', join_order: 3, score: 0, is_connected: true, is_bot: true }

function show(meId: string, { players = [...people, bot], maxPlayers = 6, kind = 'private' as const } = {}) {
  const addBot = vi.fn()
  const removeBot = vi.fn()
  useRoomStore.setState({
    room: { id: 'r', code: 'C', host_id: 'u1', room_kind: kind, status: 'lobby', max_players: maxPlayers,
      winning_score: 3, round_timer_seconds: 90, decks: [], matchmaking_fill_expires_at: null },
    players,
    addBot,
    removeBot,
  })
  render(<MemoryRouter><LobbyView meId={meId} /></MemoryRouter>)
  return { addBot, removeBot }
}

describe('LobbyView bots', () => {
  beforeEach(() => {
    cleanup()
    useRoomStore.getState().disconnect()
  })

  it('lets the host add a bot and remove one', () => {
    const { addBot, removeBot } = show('u1')
    fireEvent.click(screen.getByRole('button', { name: '+ Add bot' }))
    expect(addBot).toHaveBeenCalledOnce()
    fireEvent.click(screen.getByRole('button', { name: 'Remove Botbert' }))
    expect(removeBot).toHaveBeenCalledWith('b1')
    // People never get a remove button.
    expect(screen.queryByRole('button', { name: 'Remove p2' })).toBeNull()
    expect(screen.getByText('Bot')).toBeTruthy()
  })

  it('shows guests the bot tag but no bot controls', () => {
    show('u2')
    expect(screen.getByText('Bot')).toBeTruthy()
    expect(screen.queryByRole('button', { name: '+ Add bot' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Remove Botbert' })).toBeNull()
  })

  it('disables adding when the room is full', () => {
    show('u1', { maxPlayers: 3 })
    expect((screen.getByRole('button', { name: 'Room is full' }) as HTMLButtonElement).disabled).toBe(true)
  })
})
