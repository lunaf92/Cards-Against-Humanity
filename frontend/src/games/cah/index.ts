import { lazy } from 'react'
import { playSound, vibrate } from '../../sound/sfx'
import type { GameModule } from '../types'
import type { CahSummary } from './types'

export const cah: GameModule = {
  id: 'cah',
  name: 'Cards Against Humanity',
  minPlayers: 3,
  Screen: lazy(() => import('./CahScreen')),

  onEvent({ type, data }, { meId, notify }) {
    switch (type) {
      case 'round.started':
        if (data.czar_id === meId) {
          playSound('judge')
          vibrate([60, 60, 60])
        }
        return
      case 'round.judging':
        playSound('all_in')
        return
      case 'round.timer_expired':
        notify('info', "Time's up! Cards were played automatically.")
        return
      case 'round.judging_expired':
        notify('info', 'The judge ran out of time, so a random winner was picked.')
        return
      case 'round.result':
        if (data.winner_player_id && data.winner_player_id === meId) {
          playSound('round_win')
          vibrate(200)
        } else playSound('round')
        return
    }
  },

  errorText: {
    INVALID_CARD_SELECTION: "Those cards can't be played.",
    DUPLICATE_SUBMISSION: 'You already played this round.',
    NOT_CZAR: 'Only the judge can pick the winner.',
  },

  resultTitle(result, { meId, players }) {
    const winnerId = (result.summary as unknown as CahSummary).winner_player_id
    if (winnerId === meId) return 'You won! 🏆'
    const winner = players.find((p) => p.player_id === winnerId)
    return winner ? `${winner.display_name} wins!` : null
  },
}
