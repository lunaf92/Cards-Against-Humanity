import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { decksApi } from '../api/endpoints'
import type { DeckSummary } from '../api/types'

// Every built-in pack and expansion, so players can read the cards before picking packs for a room.
export default function PacksPage() {
  const navigate = useNavigate()
  const [packs, setPacks] = useState<DeckSummary[] | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    decksApi
      .usable()
      .then((list) => setPacks(list.filter((d) => d.is_builtin)))
      .catch((err: unknown) => setError(err instanceof Error ? err.message : 'Could not load the packs'))
  }, [])

  const total = (packs ?? []).reduce((n, p) => n + p.black_count + p.white_count, 0)

  return (
    <main className="screen decks">
      <header className="topbar">
        <button className="btn ghost small" onClick={() => navigate('/')}>
          ← Home
        </button>
        <span className="grow center">
          <strong>Card packs</strong>
        </span>
        <span className="topbar-spacer" />
      </header>

      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {packs === null && !error && <p className="muted center">Loading…</p>}
      {packs && (
        <p className="hint center">
          {packs.length} packs · {total.toLocaleString()} cards. Tap a pack to read its cards.
        </p>
      )}
      {packs && packs.length > 0 && (
        <ul className="deck-cards">
          {packs.map((p) => (
            <li key={p.id}>
              <Link to={`/decks/${p.id}`} className="panel deck-tile">
                <span className="deck-tile-name">{p.name}</span>
                <span className="muted">
                  {p.black_count} black · {p.white_count} white
                </span>
                {p.is_default && (
                  <span className="badges">
                    <span className="badge ok">In new rooms</span>
                  </span>
                )}
              </Link>
            </li>
          ))}
        </ul>
      )}
    </main>
  )
}
