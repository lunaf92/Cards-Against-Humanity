import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { WSEnvelope } from '../api/types'
import { useRoomStore } from './roomStore'

const ROOM = {
  id: 'r1', code: 'ABC123', host_id: 'u1', room_kind: 'private' as const, status: 'lobby' as const,
  max_players: 10, winning_score: 8, round_timer_seconds: 90, decks: [],
  matchmaking_fill_expires_at: null,
}
const players = ['u1', 'u2', 'u3'].map((id, i) => ({
  player_id: id, display_name: `p${i + 1}`, join_order: i + 1, score: 0, is_connected: true,
}))

function ev(event: string, payload: unknown): WSEnvelope {
  return { version: 'v1', event, room_id: 'r1', message_id: 'm', timestamp: '', correlation_id: null, payload: payload as Record<string, unknown> }
}

describe('roomStore.applyEvent', () => {
  beforeEach(() => {
    useRoomStore.getState().disconnect()
    useRoomStore.getState().applyEvent(ev('room.state_sync', { room: ROOM, players, game: null }))
  })

  it('keeps the latest game.state and ignores older copies', () => {
    const apply = useRoomStore.getState().applyEvent
    const view = {
      round_id: 'rd1', round_number: 1, czar_id: 'u1', status: 'waiting', submitted_count: 0,
      required_count: 2, submitted_player_ids: [], has_submitted: false,
      black_card: { id: 'b', text: 'Why ___?', pick: 1 }, hand: ['w1'],
      hand_cards: [{ id: 'w1', text: 'Cats' }], phase_expires_at: null, scores: {}, last_result: null,
    }
    const state = (version: number, v: object) => ({
      game_id: 'cah', status: 'active', version, players: [], timers: {}, result: null, view: v,
    })
    apply(ev('game.state', state(2, view)))
    let s = useRoomStore.getState()
    expect(s.room?.status).toBe('in_progress')
    expect((s.game?.view as { hand_cards: unknown }).hand_cards).toEqual([{ id: 'w1', text: 'Cats' }])

    apply(ev('game.state', state(1, { ...view, round_number: 99 })))
    s = useRoomStore.getState()
    expect(s.game?.version).toBe(2)

    apply(ev('game.state', state(3, { ...view, status: 'judging' })))
    expect((useRoomStore.getState().game?.view as { status: string }).status).toBe('judging')
  })

  it("hands game events and error codes to the running game's module", () => {
    const apply = useRoomStore.getState().applyEvent
    // No game yet: nothing knows what this event means.
    apply(ev('game.event', { type: 'round.timer_expired', data: { round_id: 'rd1' } }))
    expect(useRoomStore.getState().notices).toHaveLength(0)

    apply(ev('game.state', {
      game_id: 'cah', status: 'active', version: 1, players: [], timers: {}, result: null, view: {},
    }))
    apply(ev('game.event', { type: 'round.timer_expired', data: { round_id: 'rd1' } }))
    expect(useRoomStore.getState().notices.at(-1)?.text).toContain("Time's up")
    apply(ev('error', { code: 'NOT_CZAR', message: 'raw' }))
    expect(useRoomStore.getState().notices.at(-1)?.text).toBe('Only the judge can pick the winner.')
  })

  it('tracks host changes, config updates and removals', () => {
    const apply = useRoomStore.getState().applyEvent
    apply(ev('room.host_changed', { previous_host_id: 'u1', new_host_id: 'u2' }))
    apply(ev('room.config_updated', { room: { ...ROOM, host_id: 'u2', winning_score: 5 } }))
    apply(ev('player.removed_timeout', { player_id: 'u3', reason: 'reconnect_timeout' }))
    const s = useRoomStore.getState()
    expect(s.room?.host_id).toBe('u2')
    expect(s.room?.winning_score).toBe(5)
    expect(s.players.map((p) => p.player_id)).toEqual(['u1', 'u2'])
    expect(s.notices.at(-1)?.text).toContain('p3')
  })

  it('ends the game on game.over', () => {
    useRoomStore.getState().applyEvent(ev('game.over', {
      winners: [],
      summary: { winner_player_id: null, reason: 'not_enough_players', scoreboard: [{ player_id: 'u1', score: 2 }] },
    }))
    const s = useRoomStore.getState()
    expect(s.room?.status).toBe('finished')
    expect(s.gameOver?.summary.reason).toBe('not_enough_players')
    expect(s.players.find((p) => p.player_id === 'u1')?.score).toBe(2)
  })

  it('shows a reaction bubble per player and hides it after a while', () => {
    vi.useFakeTimers()
    const apply = useRoomStore.getState().applyEvent
    apply(ev('room.reaction', { player_id: 'u2', reaction_id: 'oh_come_on' }))
    expect(useRoomStore.getState().reactions.u2?.reaction_id).toBe('oh_come_on')
    vi.advanceTimersByTime(3000)
    expect(useRoomStore.getState().reactions.u2).toBeUndefined()
    vi.useRealTimers()
  })

  it('does not toast rate-limit errors', () => {
    const before = useRoomStore.getState().notices.length
    useRoomStore.getState().applyEvent(ev('error', { code: 'RATE_LIMITED', message: 'slow down' }))
    expect(useRoomStore.getState().notices.length).toBe(before)
  })

  it('adds a bot on player_joined and drops it on player_removed', () => {
    const apply = useRoomStore.getState().applyEvent
    const bot = { player_id: 'b1', display_name: 'Botbert', join_order: 4, score: 0, is_connected: true, is_bot: true }
    apply(ev('room.player_joined', { player: bot }))
    expect(useRoomStore.getState().players.map((p) => p.player_id)).toEqual(['u1', 'u2', 'u3', 'b1'])
    apply(ev('room.player_removed', { player_id: 'b1', reason: 'bot_removed' }))
    expect(useRoomStore.getState().players.map((p) => p.player_id)).toEqual(['u1', 'u2', 'u3'])
  })
})
