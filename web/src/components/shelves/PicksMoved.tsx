import type { PicksAsked } from '../../lib/shelves'

/**
 * The winners' picks a save or copy changes, as the server listed them before writing anything
 * (Javier's call, 2026-12-04: warn, then save). After the show each pick reads what its spot holds
 * then, so the person sees what it named and what it will name.
 */
export function PicksMoved({ asked }: { asked: PicksAsked }) {
  const shows = [...new Set(asked.picksMoved.map((m) => m.show))]
  return (
    <div className="bp-picks" data-testid="picks-moved">
      <ul className="bp-moves">
        {asked.picksMoved.map((m) => (
          <li key={m.key}>
            <code>{m.code}</code>
            <span>
              {m.was ?? 'Empty'} <span aria-hidden="true">→</span> <span className="sr-only">becomes</span> {m.now ?? (m.gone ? 'no spot (it goes away)' : 'empty')}
              {shows.length > 1 && <small className="bp-meta"> · {m.show}</small>}
            </span>
          </li>
        ))}
      </ul>
      <p className="bp-hint">
        {asked.unknownTyped ? "A laptop's clock can't tell who typed what, so this lists every spot whose product changes. " : 'A winner typed each of these. '}
        After the show, each of these picks reads what its spot holds then.
      </p>
    </div>
  )
}
