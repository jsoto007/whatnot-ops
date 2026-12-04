import { useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { ApiError, api, apiGet } from '../../lib/api'
import { fmtLongDate, plural } from '../../lib/format'
import { LETTERS, arrivals, fetchShelves, shelvesKey, type CopySource, type ShelfLayout, type ShelfScope } from '../../lib/shelves'
import { Modal } from '../Modal'

type From = 'shop' | number

/**
 * Copy shelving units into this layout, from the shop's or any show's: all of them or some,
 * with their products or as empty shelves. Copied units are added next to the ones here and
 * nothing here changes; the preview says which letter each one will have, as the server
 * decides it (lib/shelves.ts arrivals, checked against the layout that comes back).
 */
export function CopyUnits({
  target,
  targetLetters,
  onClose,
  onDone,
}: {
  target: ShelfScope
  targetLetters: string[]
  onClose: () => void
  onDone: (layout: ShelfLayout, moved: { from: string; to: string }[]) => void
}) {
  const sources = useQuery({ queryKey: ['shelves', 'sources'], queryFn: () => apiGet<{ sources: CopySource[] }>('/api/shelves/sources') })
  const offered = (sources.data?.sources ?? []).filter((s) => s.units > 0)
  const [picked, setPicked] = useState<From | null>(null)
  const from: From | null = picked ?? (offered[0] ? (offered[0].kind === 'shop' ? 'shop' : offered[0].showId!) : null)
  const source = offered.find((s) => (s.kind === 'shop' ? from === 'shop' : s.showId === from))
  const scope: ShelfScope | null = from === null ? null : from === 'shop' ? { kind: 'shop' } : { kind: 'show', showId: String(from) }
  const detail = useQuery({ queryKey: scope ? shelvesKey(scope) : ['shelves', 'none'], queryFn: () => fetchShelves(scope!), enabled: scope !== null })
  // Unticked letters per source; everything is ticked at first.
  const [off, setOff] = useState<Record<string, string[]>>({})
  const [products, setProducts] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const letters = source?.letters ?? []
  const skipped = off[String(from)] ?? []
  // In the source's own order: the server copies them in that order.
  const chosen = letters.filter((x) => !skipped.includes(x))
  const plan = arrivals(chosen, targetLetters)
  const room = LETTERS.length - targetLetters.length
  const toggle = (letter: string) => setOff((o) => ({ ...o, [String(from)]: skipped.includes(letter) ? skipped.filter((x) => x !== letter) : [...skipped, letter] }))
  const sizeOf = (letter: string) => {
    const unit = detail.data?.layout.units.find((u) => u.letter === letter)
    return unit ? `${plural(unit.shelves.length, 'shelf', 'shelves')} · ${plural(unit.shelves.flat().length, 'spot', 'spots')}` : ''
  }
  const here = target.kind === 'shop' ? "the shop's shelves" : 'this show'
  const nameOf = (s: CopySource) =>
    s.kind === 'shop' ? "The shop's shelves" : target.kind === 'show' && String(s.showId) === target.showId ? 'This show' : [s.date ? fmtLongDate(s.date) : '', s.title].filter(Boolean).join(' · ')

  const copy = useMutation({
    mutationFn: () =>
      api<{ layout: ShelfLayout; came: number }>('POST', '/api/shelves/copy', {
        from,
        to: target.kind === 'shop' ? 'shop' : Number(target.showId),
        letters: chosen,
        products,
      }),
    onSuccess: (r) => {
      // Say what the server did: the units it added come last, in order.
      const came = r.layout.units.slice(r.layout.units.length - r.came).map((u) => u.letter)
      onDone(
        r.layout,
        chosen.map((x, i) => ({ from: x, to: came[i] ?? plan?.[i]?.to ?? x })),
      )
    },
    onError: (e) => setError(e instanceof ApiError ? e.message : 'Could not copy the units. Try again.'),
  })

  return (
    <Modal
      title="Copy shelving units"
      sub={`Into ${here}. Copied units are added next to the ones here; nothing already here changes.`}
      onClose={onClose}
      className="bp-dialog"
      footer={
        <>
          <button type="button" className="bp-btn" onClick={onClose}>
            Cancel
          </button>
          <button type="button" className="bp-btn primary" disabled={!plan || !chosen.length || copy.isPending} onClick={() => copy.mutate()}>
            {copy.isPending ? 'Copying…' : `Copy ${plural(chosen.length, 'unit', 'units')}`}
          </button>
        </>
      }
    >
      <div className="bp-dialog-body" data-testid="copy-units">
        {sources.isPending ? (
          <p className="bp-hint">Loading…</p>
        ) : !offered.length ? (
          <p className="bp-hint">There are no shelving units to copy yet. Lay out the shop’s shelves in Inventory › Shelves first.</p>
        ) : (
          <>
            <fieldset className="bp-fieldset">
              <legend>Copy from</legend>
              {offered.map((s) => {
                const value = s.kind === 'shop' ? 'shop' : String(s.showId)
                return (
                  <label className="bp-choice" key={value}>
                    <input type="radio" name="copy-from" checked={String(from) === value} onChange={() => setPicked(s.kind === 'shop' ? 'shop' : s.showId!)} />
                    <span className="grow">
                      <b>{nameOf(s)}</b>
                      <small>{s.kind === 'shop' ? 'Laid out in Inventory › Shelves' : 'Show'}</small>
                    </span>
                    <span className="mono" aria-label={`Units ${s.letters.join(', ')}`}>
                      {s.letters.join(' ')}
                    </span>
                  </label>
                )
              })}
            </fieldset>

            <fieldset className="bp-fieldset">
              <legend>Units</legend>
              <div className="bp-chips">
                {letters.map((x) => (
                  <label className="bp-choice" key={x}>
                    <input type="checkbox" checked={chosen.includes(x)} onChange={() => toggle(x)} aria-label={`Unit ${x}`} />
                    <span className="bp-letter" aria-hidden="true">
                      {x}
                    </span>
                    <span className="grow">
                      <b>Unit {x}</b>
                      <small className="bp-meta">{sizeOf(x)}</small>
                    </span>
                  </label>
                ))}
              </div>
            </fieldset>

            <fieldset className="bp-fieldset">
              <legend>What comes</legend>
              <div className="bp-segment">
                <label>
                  <input type="radio" name="copy-what" checked={products} onChange={() => setProducts(true)} />
                  Shelves and products
                </label>
                <label>
                  <input type="radio" name="copy-what" checked={!products} onChange={() => setProducts(false)} />
                  Shelves only, spots empty
                </label>
              </div>
            </fieldset>

            <div className="bp-arrive" data-testid="copy-preview">
              <span className="bp-label">How they arrive</span>
              {plan ? (
                <>
                  <span className="mono">
                    {plan.map((m) => (
                      <span key={m.from}>
                        {m.from} → {m.to}
                      </span>
                    ))}
                  </span>
                  <span className="bp-hint">
                    A unit keeps its letter when no unit here has it, so its codes still name the same spots; otherwise it takes the next free letter.
                    {products ? ' A product no longer in use comes as an empty spot.' : ''}
                  </span>
                </>
              ) : (
                <span className="bp-hint">There is room for {plural(room, 'more unit', 'more units')} here (A to Z): untick some.</span>
              )}
            </div>
          </>
        )}
        {error && (
          <p className="bp-error" role="alert">
            {error}
          </p>
        )}
      </div>
    </Modal>
  )
}
