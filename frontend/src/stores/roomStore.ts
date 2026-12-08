import { create } from 'zustand'
import type {
  GameEvent,
  GameResult,
  GameState,
  Player,
  Room,
  StateSyncPayload,
  WSEnvelope,
  WSErrorPayload,
} from '../api/types'
import { RoomSocket, type SocketStatus } from '../ws/roomSocket'
import { REACTION_COOLDOWN_MS, REACTION_SHOW_MS } from '../reactions'
import { playSound } from '../sound/sfx'
import { gameModule } from '../games'

type Scoreboard = { player_id: string; score: number }[]

// The scoreboard a game's result carries, if it keeps scores.
function scoreboardOf(result: GameResult | null): Scoreboard | undefined {
  const board = result?.summary.scoreboard
  return Array.isArray(board) ? (board as Scoreboard) : undefined
}

export interface Notice {
  id: number
  kind: 'info' | 'error'
  text: string
}

interface RoomState {
  roomId: string | null
  meId: string | null
  // Latest reaction per player while its bubble is showing; `key` changes on every new one.
  reactions: Record<string, { reaction_id: string; key: number }>
  reactionReadyAt: number
  room: Room | null
  players: Player[]
  // The latest game.state the server sent this player (any game; CAH today).
  game: GameState | null
  socketStatus: SocketStatus
  fatalError: string | null
  countdownExpiresAt: string | null
  reconnectDeadlines: Record<string, string>
  // The result of the room's finished game.
  gameOver: GameResult | null
  notices: Notice[]
  connect: (roomId: string, meId: string) => void
  sendReaction: (reactionId: string) => boolean
  disconnect: () => void
  startGame: () => void
  addBot: () => void
  removeBot: (playerId: string) => void
  sendCommand: (command: string, payload?: Record<string, unknown>) => void
  requestSync: () => void
  dismissNotice: (id: number) => void
  applyEvent: (event: WSEnvelope) => void
}

let socket: RoomSocket | null = null
let noticeSeq = 0

const initial = {
  roomId: null,
  meId: null,
  reactions: {},
  reactionReadyAt: 0,
  room: null,
  players: [],
  game: null,
  socketStatus: 'closed' as SocketStatus,
  fatalError: null,
  countdownExpiresAt: null,
  reconnectDeadlines: {},
  gameOver: null,
  notices: [],
}

function withScores(players: Player[], scores: Scoreboard | undefined): Player[] {
  if (!scores) return players
  const byId = new Map(scores.map((s) => [s.player_id, s.score]))
  return players.map((p) => (byId.has(p.player_id) ? { ...p, score: byId.get(p.player_id)! } : p))
}

function patchPlayer(players: Player[], id: string, patch: Partial<Player>): Player[] {
  return players.map((p) => (p.player_id === id ? { ...p, ...patch } : p))
}

const ERROR_TEXT: Record<string, string> = {
  NOT_HOST: 'Only the host can do that.',
  GAME_NOT_ACTIVE: 'The game is not running.',
  ROOM_FULL: 'The room is full.',
  NO_BOTS_LEFT: 'Every bot is already here.',
  NOT_A_BOT: 'Only bots can be removed.',
}

export const useRoomStore = create<RoomState>((set, get) => {
  const notify = (kind: Notice['kind'], text: string) =>
    set((s) => ({ notices: [...s.notices.slice(-2), { id: ++noticeSeq, kind, text }] }))

  return {
    ...initial,

    connect(roomId, meId) {
      if (socket && get().roomId === roomId) return
      socket?.stop()
      set({ ...initial, roomId, meId })
      socket = new RoomSocket(roomId, {
        onEvent: (e) => get().applyEvent(e),
        onStatus: (socketStatus) => set({ socketStatus }),
        onFatal: (_code, reason) => set({ fatalError: reason }),
      })
      socket.start()
    },

    disconnect() {
      socket?.stop()
      socket = null
      set({ ...initial })
    },

    startGame: () => void socket?.send('lobby.start_game'),
    // Host-only lobby actions; the server answers with room.player_joined / room.player_removed.
    addBot: () => void socket?.send('lobby.add_bot'),
    removeBot: (playerId) => void socket?.send('lobby.remove_bot', { player_id: playerId }),
    // A move in the running game; the game's rules check it on the server.
    sendCommand: (command, payload = {}) => void socket?.send('game.command', { command, payload }),
    requestSync: () => void socket?.send('room.state_sync.request'),
    // Client-side cooldown mirrors the server's 2 s limit so the tray can show it.
    sendReaction(reactionId) {
      if (Date.now() < get().reactionReadyAt) return false
      if (!socket?.send('room.reaction', { reaction_id: reactionId })) return false
      set({ reactionReadyAt: Date.now() + REACTION_COOLDOWN_MS })
      return true
    },
    dismissNotice: (id) => set((s) => ({ notices: s.notices.filter((n) => n.id !== id) })),

    // Fold one server event into local state; unknown events are ignored per protocol.
    applyEvent({ event, payload: raw }) {
      const p = raw as Record<string, unknown>
      const s = get()
      switch (event) {
        case 'room.state_sync': {
          const sync = raw as unknown as StateSyncPayload
          set({
            room: sync.room,
            players: sync.players,
            game: sync.game,
            gameOver: sync.game?.status === 'over' ? sync.game.result : null,
            countdownExpiresAt:
              sync.room.status === 'matchmaking_lobby' ? sync.room.matchmaking_fill_expires_at : null,
          })
          return
        }
        case 'room.player_joined': {
          const player = p.player as Player
          set({ players: [...s.players.filter((x) => x.player_id !== player.player_id), player] })
          return
        }
        case 'room.player_left':
          set({ players: patchPlayer(s.players, p.player_id as string, { is_connected: false }) })
          s.requestSync()
          return
        case 'room.host_changed':
          if (s.room) set({ room: { ...s.room, host_id: p.new_host_id as string } })
          return
        case 'room.config_updated':
          set({ room: { ...(s.room ?? {}), ...(p.room as Room) } })
          return
        case 'matchmaking.countdown_started':
        case 'matchmaking.countdown_reset':
          set({ countdownExpiresAt: p.expires_at as string })
          return
        case 'matchmaking.countdown_canceled':
          set({ countdownExpiresAt: null })
          return
        case 'matchmaking.locked':
          set({ countdownExpiresAt: null })
          s.requestSync()
          return
        case 'game.state': {
          const next = raw as unknown as GameState
          // Ignore a late copy of an older state of the same game.
          if (s.game && s.game.game_id === next.game_id && s.game.status === next.status && next.version < s.game.version) return
          set({
            game: next,
            room: s.room && next.status === 'active' ? { ...s.room, status: 'in_progress' } : s.room,
            gameOver: next.status === 'active' ? null : s.gameOver,
          })
          return
        }
        case 'game.event':
          // Each game turns its own events into sounds and notices.
          gameModule(s.game?.game_id)?.onEvent?.(raw as unknown as GameEvent, { meId: s.meId, notify })
          return
        case 'game.over': {
          const over = raw as unknown as GameResult
          set({
            room: s.room ? { ...s.room, status: 'finished' } : s.room,
            players: withScores(s.players, scoreboardOf(over)),
            gameOver: over,
          })
          playSound('game_over')
          return
        }
        case 'room.reaction': {
          const playerId = p.player_id as string
          const key = ++noticeSeq
          set({ reactions: { ...s.reactions, [playerId]: { reaction_id: p.reaction_id as string, key } } })
          playSound('reaction', 0.5)
          window.setTimeout(() => {
            const current = get().reactions[playerId]
            if (current?.key !== key) return
            const rest = { ...get().reactions }
            delete rest[playerId]
            set({ reactions: rest })
          }, REACTION_SHOW_MS)
          return
        }
        case 'player.reconnect_window_started':
          set({
            players: patchPlayer(s.players, p.player_id as string, { is_connected: false }),
            reconnectDeadlines: { ...s.reconnectDeadlines, [p.player_id as string]: p.expires_at as string },
          })
          return
        case 'player.reconnected': {
          const rest = { ...s.reconnectDeadlines }
          delete rest[p.player_id as string]
          set({
            players: patchPlayer(s.players, p.player_id as string, { is_connected: true }),
            reconnectDeadlines: rest,
          })
          return
        }
        case 'room.player_removed':
          // A bot taken out by the host (or after the last person left).
          set({ players: s.players.filter((x) => x.player_id !== p.player_id) })
          return
        case 'player.removed_timeout': {
          const gone = s.players.find((x) => x.player_id === p.player_id)
          set({ players: s.players.filter((x) => x.player_id !== p.player_id) })
          if (gone) notify('info', `${gone.display_name} left the game.`)
          s.requestSync()
          return
        }
        case 'error': {
          const err = raw as unknown as WSErrorPayload
          if (err.code === 'INTERNAL_ERROR') s.requestSync()
          // The tray already enforces the cooldown; a server refusal needs no toast.
          if (err.code === 'RATE_LIMITED') return
          notify('error', ERROR_TEXT[err.code] ?? gameModule(s.game?.game_id)?.errorText?.[err.code] ?? err.message)
          return
        }
        default:
          return
      }
    },
  }
})
