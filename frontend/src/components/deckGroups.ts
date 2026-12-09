import type { DeckSummary } from '../api/types'

// Built-in pack categories (set by the seeder), in the order the picker shows them.
const CATEGORIES: { key: string; label: string }[] = [
  { key: 'core', label: 'Core game' },
  { key: 'themed', label: 'Themed packs' },
  { key: 'holiday', label: 'Holidays' },
  { key: 'politics', label: 'Politics' },
  { key: 'promo', label: 'Promos and oddities' },
  { key: 'regional', label: 'Regional' },
  { key: 'family', label: 'Family Edition' },
]

export interface DeckGroup {
  key: string
  label: string
  decks: DeckSummary[]
}

// Groups opened when the picker first shows.
export const OPEN_AT_FIRST = ['core', 'own']

// Case-insensitive name filter; an empty query keeps everything.
export function matchesQuery(deck: DeckSummary, query: string): boolean {
  const q = query.trim().toLowerCase()
  return q === '' || deck.name.toLowerCase().includes(q)
}

// Split decks into the picker's sections: built-in categories, other built-ins, then the user's own decks.
export function groupDecks(decks: DeckSummary[]): DeckGroup[] {
  const known = new Set(CATEGORIES.map((c) => c.key))
  const builtin = decks.filter((d) => d.is_builtin)
  const groups: DeckGroup[] = CATEGORIES.map((c) => ({
    ...c,
    decks: builtin.filter((d) => d.category === c.key),
  }))
  groups.push({
    key: 'other',
    label: 'Other packs',
    decks: builtin.filter((d) => !d.category || !known.has(d.category)),
  })
  groups.push({ key: 'own', label: 'Your decks', decks: decks.filter((d) => !d.is_builtin) })
  return groups.filter((g) => g.decks.length > 0)
}
