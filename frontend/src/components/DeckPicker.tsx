import { useEffect, useRef, useState } from 'react'
import type { DeckSummary } from '../api/types'
import { OPEN_AT_FIRST, groupDecks, matchesQuery, sectionTitleBefore, type DeckGroup } from './deckGroups'

const HAND_SIZE = 10

interface Props {
  decks: DeckSummary[]
  selected: string[]
  onChange: (ids: string[]) => void
  // Players the deck has to deal for; at least 3.
  players: number
  disabled?: boolean
}

// Collapsible deck chooser: a search box, then folding groups of packs with a tick box per group.
export function DeckPicker({ decks, selected, onChange, players, disabled }: Props) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [openGroups, setOpenGroups] = useState<string[]>(OPEN_AT_FIRST)
  const chosen = decks.filter((d) => selected.includes(d.id))
  const black = chosen.reduce((n, d) => n + d.black_count, 0)
  const white = chosen.reduce((n, d) => n + d.white_count, 0)
  const needWhite = Math.max(3, players) * HAND_SIZE
  const tooSmall = black < 1 || white < needWhite

  // Never leave the room with no decks at all.
  const apply = (next: string[]) => {
    if (next.length > 0) onChange(next)
  }
  const toggle = (id: string) =>
    apply(selected.includes(id) ? selected.filter((x) => x !== id) : [...selected, id])
  // Tick every shown deck of a group, or untick them all when all are ticked.
  const toggleGroup = (ids: string[]) => {
    const all = ids.every((id) => selected.includes(id))
    apply(all ? selected.filter((id) => !ids.includes(id)) : [...new Set([...selected, ...ids])])
  }
  const flip = (key: string) =>
    setOpenGroups((keys) => (keys.includes(key) ? keys.filter((k) => k !== key) : [...keys, key]))

  const searching = query.trim() !== ''
  const groups = groupDecks(decks.filter((d) => matchesQuery(d, query)))
  const summary =
    chosen.length === 0
      ? 'No decks'
      : chosen.length === 1
        ? chosen[0].name
        : `${chosen[0].name} + ${chosen.length - 1} more`

  return (
    <div className="deck-picker">
      <button
        type="button"
        className="deck-summary"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
      >
        <span className="deck-summary-label">Decks</span>
        <span className="deck-summary-value">{summary}</span>
        <span className="muted">{open ? '▴' : '▾'}</span>
      </button>
      <p className={tooSmall ? 'hint error' : 'hint'}>
        {chosen.length} {chosen.length === 1 ? 'deck' : 'decks'} · {black} black · {white} white cards
        {tooSmall && ` · need at least 1 black and ${needWhite} white`}
      </p>
      {open && (
        <div className="deck-list">
          <input
            type="search"
            className="deck-search"
            placeholder="Find a pack"
            aria-label="Find a pack"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          {!disabled && !searching && (
            <div className="row">
              <button type="button" className="btn ghost small" onClick={() => onChange(decks.map((d) => d.id))}>
                All
              </button>
              <button
                type="button"
                className="btn ghost small"
                onClick={() => apply(decks.filter((d) => d.is_default).map((d) => d.id))}
              >
                Default
              </button>
            </div>
          )}
          {groups.length === 0 && <p className="muted">No pack matches “{query.trim()}”.</p>}
          {groups.map((g, i) => (
            <PickerGroup
              key={g.key}
              title={sectionTitleBefore(groups, i)}
              group={g}
              expanded={searching || openGroups.includes(g.key)}
              onFlip={() => flip(g.key)}
              selected={selected}
              toggle={toggle}
              toggleGroup={toggleGroup}
              disabled={disabled}
            />
          ))}
        </div>
      )}
    </div>
  )
}

function PickerGroup({
  title,
  group,
  expanded,
  onFlip,
  selected,
  toggle,
  toggleGroup,
  disabled,
}: {
  title: string | null
  group: DeckGroup
  expanded: boolean
  onFlip: () => void
  selected: string[]
  toggle: (id: string) => void
  toggleGroup: (ids: string[]) => void
  disabled?: boolean
}) {
  const ids = group.decks.map((d) => d.id)
  const ticked = ids.filter((id) => selected.includes(id)).length
  const box = useRef<HTMLInputElement>(null)
  // A partly chosen group shows the "some" state on its tick box.
  useEffect(() => {
    if (box.current) box.current.indeterminate = ticked > 0 && ticked < ids.length
  }, [ticked, ids.length])

  return (
    <section className="deck-group">
      {title && <h3 className="deck-section-title">{title}</h3>}
      <div className="deck-group-head">
        <input
          ref={box}
          type="checkbox"
          checked={ticked === ids.length}
          onChange={() => toggleGroup(ids)}
          disabled={disabled}
          aria-label={`All of ${group.label}`}
        />
        <button type="button" className="deck-group-toggle" onClick={onFlip} aria-expanded={expanded}>
          <span className="deck-group-title">{group.label}</span>
          <span className="muted deck-counts">
            {ticked} of {ids.length}
          </span>
          <span className="muted">{expanded ? '▴' : '▾'}</span>
        </button>
      </div>
      {expanded &&
        group.decks.map((d) => (
          <label key={d.id} className={disabled ? 'deck-row locked' : 'deck-row'}>
            <input
              type="checkbox"
              checked={selected.includes(d.id)}
              onChange={() => toggle(d.id)}
              disabled={disabled}
            />
            <span className="deck-name">
              {d.name}
              <span className="deck-counts muted">
                {d.black_count} black · {d.white_count} white
              </span>
            </span>
          </label>
        ))}
    </section>
  )
}
