import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { decksApi } from '../api/endpoints'
import type { DeckSummary } from '../api/types'
import { groupDecks, matchesQuery, sectionTitleBefore } from '../components/deckGroups'

// Every built-in pack and expansion, so players can read the cards before picking packs for a room.
export default function PacksPage() {
  const navigate = useNavigate()
  const [packs, setPacks] = useState<DeckSummary[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [openGroups, setOpenGroups] = useState<string[]>(['core'])

  useEffect(() => {
    decksApi
      .usable()
      .then((list) => setPacks(list.filter((d) => d.is_builtin)))
      .catch((err: unknown) => setError(err instanceof Error ? err.message : 'Could not load the packs'))
  }, [])

  const total = (packs ?? []).reduce((n, p) => n + p.black_count + p.white_count, 0)
  const searching = query.trim() !== ''
  const groups = groupDecks((packs ?? []).filter((p) => matchesQuery(p, query)))
  const flip = (key: string) =>
    setOpenGroups((keys) => (keys.includes(key) ? keys.filter((k) => k !== key) : [...keys, key]))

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
        <input
          type="search"
          className="deck-search"
          placeholder="Find a pack"
          aria-label="Find a pack"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      )}
      {packs && searching && groups.length === 0 && <p className="muted center">No pack matches “{query.trim()}”.</p>}
      {groups.map((g, i) => {
        const title = sectionTitleBefore(groups, i)
        const expanded = searching || openGroups.includes(g.key)
        const cards = g.decks.reduce((n, p) => n + p.black_count + p.white_count, 0)
        return (
          <section key={g.key} className="packs-group">
            {title && <h3 className="deck-section-title">{title}</h3>}
            <button type="button" className="packs-group-toggle" onClick={() => flip(g.key)} aria-expanded={expanded}>
              <strong className="grow">{g.label}</strong>
              <span className="muted">
                {g.decks.length} {g.decks.length === 1 ? 'pack' : 'packs'} · {cards.toLocaleString()} cards
              </span>
              <span className="muted">{expanded ? '▴' : '▾'}</span>
            </button>
            {expanded && (
              <ul className="deck-cards">
                {g.decks.map((p) => (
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
          </section>
        )
      })}
    </main>
  )
}
