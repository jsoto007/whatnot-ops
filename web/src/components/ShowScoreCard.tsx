import { useQuery } from '@tanstack/react-query'
import { apiGet, type ShowScore } from '../lib/api'
import { plural } from '../lib/format'

type Part = 'auto' | 'confirmed' | 'byHand' | 'waiting' | 'leftUnnamed' | 'missed'

/** Each group of wins, best first, with the status colour it takes (the sales bar's own). */
const PARTS: { key: Part; tone: string; label: string }[] = [
  { key: 'auto', tone: 'fulfilled', label: 'read by itself' },
  { key: 'confirmed', tone: 'paid', label: 'suggested right, then confirmed' },
  { key: 'byHand', tone: 'reserved', label: 'fixed or named by hand' },
  { key: 'waiting', tone: 'detected', label: 'still waiting for a decision' },
  { key: 'leftUnnamed', tone: 'payment_failed', label: 'shipped with no product named' },
  { key: 'missed', tone: 'cancelled', label: 'paid on Whatnot, missing here' },
]

/** How well the app read this show: the share of wins nobody had to correct, and where the rest went. */
export function ShowScoreCard({ showId }: { showId: string }) {
  const q = useQuery({ queryKey: ['show-score', showId], queryFn: () => apiGet<{ score: ShowScore | null }>(`/api/shows/${showId}/score`) })
  const s = q.data?.score
  if (!s) return null
  const total = s.wins + (s.missed ?? 0)
  const parts = PARTS.map((p) => ({ ...p, n: s[p.key] ?? 0 })).filter((p) => p.n > 0)
  const notes: string[] = []
  if (s.wrongSuggestion) notes.push(`The app suggested the wrong product for ${plural(s.wrongSuggestion, 'win', 'wins')}.`)
  if (s.notInChat) notes.push(`${plural(s.notInChat, 'win', 'wins')} came only from Whatnot's orders: the recorded chat never showed ${s.notInChat === 1 ? 'it' : 'them'}.`)
  if (s.stockOff) notes.push(`A stock count after the show corrected ${plural(s.stockOff.products, 'product', 'products')} it sold, by ${plural(s.stockOff.units, 'unit', 'units')}. Other things can cause that too.`)
  if (s.over && s.missed === null) notes.push("Missed wins are not known: Whatnot's orders were not all read and applied for this show.")
  return (
    <section className="card statusbar show-score" aria-label="Show score" data-testid="show-score">
      <div className="show-score-head">
        {s.percent !== null && <span className="show-score-value">{s.percent}%</span>}
        <div>
          <h3>
            {s.percent === null ? 'Show score' : s.missed === null ? 'of the wins recorded here read right' : 'of wins read right'} {s.clean && <span className="status paid">Clean show</span>}
          </h3>
          <div className="muted small">{s.over ? `${plural(total, 'win', 'wins')}. Cancelled and declined ones are not counted.` : 'The score is worked out once the show is over. So far:'}</div>
        </div>
      </div>
      <div className="statusbar-track" aria-hidden>
        {parts.map((p) => (
          <span key={p.key} className={`seg ${p.tone}`} style={{ width: `${(100 * p.n) / total}%` }} />
        ))}
      </div>
      <ul className="statusbar-legend">
        {parts.map((p) => (
          <li key={p.key}>
            <span className={`dot ${p.tone}`} /> <b>{p.n}</b> {p.label}
          </li>
        ))}
      </ul>
      {notes.map((n) => (
        <p key={n} className="muted small show-score-note">
          {n}
        </p>
      ))}
    </section>
  )
}
