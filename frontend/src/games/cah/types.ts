import type { BlackCard, Submission, WhiteCard } from '../../api/types'

export interface CahRoundResult {
  round_id: string
  winner_player_id: string | null
  winning_submission_id: string | null
  winning_texts: string[]
  black_card_text: string | null
}

// The CAH per-player view (app/games/cah/rules.py: CahRules.view).
export interface CahView {
  round_id: string
  round_number: number
  status: 'waiting' | 'judging' | 'complete'
  czar_id: string
  submitted_count: number
  required_count: number
  submitted_player_ids: string[]
  has_submitted: boolean
  black_card: BlackCard
  hand: string[]
  hand_cards: WhiteCard[]
  submissions?: Submission[]
  phase_expires_at: string | null
  scores: Record<string, number>
  last_result: CahRoundResult | null
}

// CAH's EndGame summary.
export interface CahSummary {
  winner_player_id: string | null
  reason: string
  scoreboard: { player_id: string; score: number }[]
}
