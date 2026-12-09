import type { DeckSummary } from '../api/types'

export type DeckSection = 'official' | 'fan' | 'own'

// Section titles; the user's own decks need none (their group says "Your decks").
export const SECTION_TITLES: Record<DeckSection, string | null> = {
  official: 'Official packs',
  fan: 'Other games',
  own: null,
}

// Built-in pack categories (set by the seeder), in the order the picker shows them.
// "fan-" categories are the unofficial packs, seeded only on request.
const CATEGORIES: { key: string; label: string; section: DeckSection }[] = [
  { key: 'core', label: 'Core game', section: 'official' },
  { key: 'themed', label: 'Themed packs', section: 'official' },
  { key: 'holiday', label: 'Holidays', section: 'official' },
  { key: 'politics', label: 'Politics', section: 'official' },
  { key: 'promo', label: 'Promos and oddities', section: 'official' },
  { key: 'regional', label: 'Regional', section: 'official' },
  { key: 'family', label: 'Family Edition', section: 'official' },
  { key: 'fan-party', label: 'Party games', section: 'fan' },
  { key: 'fan-series', label: 'Expansion series', section: 'fan' },
  { key: 'fan-family', label: 'Parents and kids', section: 'fan' },
  { key: 'fan-politics', label: 'Politics', section: 'fan' },
  { key: 'fan-military', label: 'Military', section: 'fan' },
  { key: 'fan-regional', label: 'Regional', section: 'fan' },
  { key: 'fan-niche', label: 'Niche and hobbies', section: 'fan' },
]

export interface DeckGroup {
  key: string
  label: string
  section: DeckSection
  decks: DeckSummary[]
}

// Groups opened when the picker first shows.
export const OPEN_AT_FIRST = ['core', 'own']

// Case-insensitive name filter; an empty query keeps everything.
export function matchesQuery(deck: DeckSummary, query: string): boolean {
  const q = query.trim().toLowerCase()
  return q === '' || deck.name.toLowerCase().includes(q)
}

// Split decks into the picker's groups: official categories, unofficial ones, then the user's own decks.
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
    section: 'fan',
    decks: builtin.filter((d) => !d.category || !known.has(d.category)),
  })
  groups.push({ key: 'own', label: 'Your decks', section: 'own', decks: decks.filter((d) => !d.is_builtin) })
  return groups.filter((g) => g.decks.length > 0)
}

// Title to show above a group when it starts a new section, else null.
export function sectionTitleBefore(groups: DeckGroup[], index: number): string | null {
  const section = groups[index].section
  if (index > 0 && groups[index - 1].section === section) return null
  // Only label the official packs when another section follows them.
  if (section === 'official' && !groups.some((g) => g.section === 'fan')) return null
  return SECTION_TITLES[section]
}
