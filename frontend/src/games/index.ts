import type { GameModule } from './types'
import { cah } from './cah'

// Every game the frontend can show, by game_id.
const GAMES: Record<string, GameModule> = {
  [cah.id]: cah,
}

// Rooms don't choose a game yet; they all play this one (ROOM_GAME_ID on the server).
export const DEFAULT_GAME_ID = cah.id

export function gameModule(gameId: string | null | undefined): GameModule | null {
  return (gameId && GAMES[gameId]) || null
}

export type { GameModule } from './types'
