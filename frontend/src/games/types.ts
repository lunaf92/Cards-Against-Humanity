import type { ComponentType } from 'react'
import type { GameEvent, GameResult, Player } from '../api/types'

export type Notify = (kind: 'info' | 'error', text: string) => void

// What a game plugs into the shared room shell. Keep this module small: it is
// loaded up front, while the game's Screen is only fetched when the game is played.
export interface GameModule {
  id: string // matches GameRules.game_id on the server
  name: string
  minPlayers: number
  // The table while the game runs. It reads useRoomStore((s) => s.game).view and
  // sends moves with sendCommand.
  Screen: ComponentType<{ meId: string }>
  // Sounds and notices for game.event messages. The screen must not depend on them.
  onEvent?: (event: GameEvent, ctx: { meId: string | null; notify: Notify }) => void
  // Friendlier text for this game's RuleError codes.
  errorText?: Record<string, string>
  // Heading on the game-over screen; the shell has a plain default.
  resultTitle?: (result: GameResult, ctx: { meId: string; players: Player[] }) => string | null
}
