import { useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { ApiError, api, apiGet } from '../../lib/api'
import { fmtLongDate, plural } from '../../lib/format'
import { LETTERS, arrivals, fetchShowLayout, onNowWords, picksAsked, type CopySource, type PicksAsked, type ShelfLayout } from '../../lib/shelves'
import { Modal } from '../Modal'
import { PicksMoved } from './PicksMoved'

type From = 'shop' | number

const and = (xs: string[]) => (xs.length < 2 ? xs.join('') : `${xs.slice(0, -1).join(', ')} and ${xs[xs.length - 1]}`)

/**
 * Copy shelving units into the shop's shelves (the only layout people edit), from a show's or
 * from the shop's own (to make another unit like one): all of them or some, with their products
 * or as empty shelves. Copied units are added next to the ones there and nothing there changes;
 * the preview says which letter each one will have, as the server decides it (lib/shelves.ts
 * arrivals, checked against the layout that comes back). A copy is a save of the shop's shelves:
 * when it changes a winner's pick in a show on now, the server copies nothing and lists those
 * picks, and the person copies anyway or changes what to copy.
 */
export function CopyUnits({ current, onClose, onDone }: { current: ShelfLayout; onClose: () => void; onDone: (layout: ShelfLayout, moved: { from: string; to: string }[]) => void }) {
  const sources = useQuery({ queryKey: ['shelves', 'sources'], queryFn: () => apiGet<{ sources: CopySource[] }>('/api/shelves/sources') })
  const offered = (sources.data?.sources ?? []).filter((s) => s.units > 0)
  const [picked, setPicked] = useState<From | null>(null)
  // A show's units first: copying the shop's own is for making another unit like one.
  const first = offered.find((s) => s.kind === 'show') ?? offered[0]
  const from: From | null = picked ?? (first ? (first.kind === 'shop' ? 'shop' : first.showId!) : null)
  const source = offered.find((s) => (s.kind === 'shop' ? from === 'shop' : s.showId === from))
  const detail = useQuery({ queryKey: ['shelves', 'show', from], queryFn: () => fetchShowLayout(from as number), enabled: typeof from === 'number' })
  const sourceLayout = from === 'shop' ? current : detail.data
  // Unticked letters per source; everything is ticked at first.
  const [off, setOff] = useState<Record<string, string[]>>({})
  const [products, setProducts] = useState(true)
  const [error, setError] = useState<string | null>(null)
  // The picks this copy would change, as the server listed them; any other choice asks again.
  const [asked, setAsked] = useState<PicksAsked | null>(null)

  const target = current.units.map((u) => u.letter)
  const letters = source?.letters ?? []
  const skipped = off[String(from)] ?? []
  // In the source's own order: the server copies them in that order.
  const chosen = letters.filter((x) => !skipped.includes(x))
  const plan = arrivals(chosen, target)
  const room = LETTERS.length - target.length
  const toggle = (letter: string) => {
    setAsked(null)
    setOff((o) => ({ ...o, [String(from)]: skipped.includes(letter) ? skipped.filter((x) => x !== letter) : [...skipped, letter] }))
  }
  const sizeOf = (letter: string) => {
    const unit = sourceLayout?.units.find((u) => u.letter === letter)
    return unit ? `${plural(unit.shelves.length, 'shelf', 'shelves')} · ${plural(unit.shelves.flat().length, 'spot', 'spots')}` : ''
  }
  const nameOf = (s: CopySource) => (s.kind === 'shop' ? "The shop's layout" : [s.date ? fmtLongDate(s.date) : '', s.title].filter(Boolean).join(' · ') || 'A show')
  const renamed = (plan ?? []).filter((m) => m.from !== m.to)

  const copy = useMutation({
    mutationFn: (acknowledged: string[]) => api<{ layout: ShelfLayout; came: number }>('POST', '/api/shelves/copy', { from, to: 'shop', letters: chosen, products, acknowledged }),
    onSuccess: (r) => {
      // Say what the server did: the units it added come last, in order.
      const came = r.layout.units.slice(r.layout.units.length - r.came).map((u) => u.letter)
      onDone(
        r.layout,
        chosen.map((x, i) => ({ from: x, to: came[i] ?? plan?.[i]?.to ?? x })),
      )
    },
    onError: (e) => {
      const question = picksAsked(e)
      setAsked(question)
      setError(question ? null : e instanceof ApiError ? e.message : 'Could not copy the units. Try again.')
    },
  })

  return (
    <Modal
      title="Copy shelving units"
      sub={
        <>
          Into <b>the shop&apos;s shelves</b>, which every show uses. Copied units are added next to the ones here; nothing already here changes.
        </>
      }
      onClose={onClose}
      className="bp-dialog"
      footer={
        <>
          <button type="button" className="bp-btn" onClick={onClose}>
            Cancel
          </button>
          {offered.length > 0 && (
            <button type="button" className="bp-btn primary" disabled={!plan || !chosen.length || copy.isPending} onClick={() => copy.mutate(asked ? asked.picksMoved.map((m) => m.key) : [])}>
              {copy.isPending ? 'Copying…' : asked ? 'Copy anyway' : `Copy ${plural(chosen.length, 'unit', 'units')}`}
            </button>
          )}
        </>
      }
    >
      <div className="bp-dialog-body" data-testid="copy-units">
        {sources.isPending ? (
          <p className="bp-hint">Loading…</p>
        ) : !offered.length ? (
          <p className="bp-hint">There are no shelving units to copy yet. Add a unit on this page first.</p>
        ) : (
          <>
            <fieldset className="bp-fieldset">
              <legend>Copy from</legend>
              {offered.map((s) => {
                const value = s.kind === 'shop' ? 'shop' : String(s.showId)
                return (
                  <label className="bp-choice" key={value}>
                    <input
                      type="radio"
                      name="copy-from"
                      checked={String(from) === value}
                      onChange={() => {
                        setAsked(null)
                        setPicked(s.kind === 'shop' ? 'shop' : s.showId!)
                      }}
                    />
                    <span className="grow">
                      <b>{nameOf(s)}</b>
                      <small>{s.kind === 'shop' ? 'These shelves: copy a unit to make another like it' : 'What this show used'}</small>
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
                  <input
                    type="radio"
                    name="copy-what"
                    checked={products}
                    onChange={() => {
                      setAsked(null)
                      setProducts(true)
                    }}
                  />
                  Shelves and products
                </label>
                <label>
                  <input
                    type="radio"
                    name="copy-what"
                    checked={!products}
                    onChange={() => {
                      setAsked(null)
                      setProducts(false)
                    }}
                  />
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
                        {m.from} <span aria-hidden="true">→</span>
                        <span className="sr-only">comes as</span> {m.to}
                      </span>
                    ))}
                  </span>
                  <span className="bp-hint">
                    A unit keeps its letter when the shop&apos;s shelves have none of it, so its codes still name the same spots.
                    {renamed.length > 0 &&
                      ` ${and(renamed.map((m) => m.from))} ${renamed.length > 1 ? 'are' : 'is'} taken here, so ${renamed.length > 1 ? 'they come' : 'it comes'} as ${and(renamed.map((m) => m.to))}.`}
                    {products ? ' A product no longer in use comes as an empty spot.' : ''}
                  </span>
                </>
              ) : (
                <span className="bp-hint">There is room for {plural(room, 'more unit', 'more units')} here (A to Z): untick some.</span>
              )}
            </div>
          </>
        )}
        {asked && (
          <div className="bp-note small" role="alert" data-testid="copy-picks">
            <span>
              <b>{onNowWords(asked)}.</b> Winners&apos; picks are read against these shelves after the show, so copying changes {asked.picksMoved.length === 1 ? 'this pick' : 'these picks'}:
            </span>
            <PicksMoved asked={asked} />
          </div>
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
