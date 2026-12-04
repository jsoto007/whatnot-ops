import { useMemo, useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError, api, apiGet, type Product } from '../../lib/api'
import { plural } from '../../lib/format'
import { invalidateSales } from '../../lib/invalidate'
import {
  EMPTY,
  MAX_QUANTITY,
  MAX_SHELVES,
  MAX_UNITS,
  MAX_UNIT_SPOTS,
  codesOf,
  draftOf,
  fetchShelves,
  nextLetter,
  payload,
  productFixed,
  savedProducts,
  shelvesKey,
  spotCount,
  type Cell,
  type DraftUnit,
  type ShelfLayout,
  type ShelfScope,
  type ShowShelves,
} from '../../lib/shelves'
import { SkuPicker } from '../SkuPicker'
import { CopyUnits } from './CopyUnits'
import '../../styles/shelves.css'

type Pos = { u: number; s: number; i: number }
type Problem = { text: string; stale: boolean }

const copyUnits = (units: DraftUnit[]): DraftUnit[] => units.map((u) => ({ letter: u.letter, shelves: u.shelves.map((row) => row.map((c) => ({ ...c }))) }))

/**
 * The shelving units board (the approved "night blueprint" design): lettered cabinets side by
 * side, each a stack of shelves whose spots number on from the top shelf down. Edits stay on
 * screen until "Save shelves"; a save names the version it read (the server answers 409 when
 * someone saved in between). On a show with wins the board holds to the server's rule: no spot
 * goes away or moves, a spot a winner typed keeps its product, new spots only at the end.
 */
export function ShelfEditor({ scope, canEdit, intro }: { scope: ShelfScope; canEdit: boolean; intro: ReactNode }) {
  const qc = useQueryClient()
  const key = shelvesKey(scope)
  const read = useQuery({ queryKey: key, queryFn: () => fetchShelves(scope) })
  const products = useQuery({ queryKey: ['products'], queryFn: () => apiGet<{ products: Product[] }>('/api/products'), enabled: canEdit })
  const [draft, setDraft] = useState<{ base: number; units: DraftUnit[] } | null>(null)
  const [selected, setSelected] = useState<Pos | null>(null)
  const [menu, setMenu] = useState<string | null>(null)
  const [problem, setProblem] = useState<Problem | null>(null)
  const [copying, setCopying] = useState(false)
  const [note, setNote] = useState<string | null>(null)

  const layout = read.data?.layout
  const wins = read.data?.hasWins ?? false
  // null (not []) when the laptops' clocks cannot tell who typed what: every spot with a product stays.
  const typed = read.data ? read.data.typedSpots : []
  const saved = useMemo(() => (layout ? savedProducts(layout) : new Map<string, number | null>()), [layout])
  const savedLetters = useMemo(() => new Set(layout?.units.map((u) => u.letter) ?? []), [layout])
  const units = useMemo(() => draft?.units ?? (layout ? draftOf(layout) : []), [draft, layout])
  const skus = useMemo(() => (products.data?.products ?? []).flatMap((p) => p.skus.map((s) => ({ ...s, productName: p.name, active: s.active !== false && p.active }))), [products.data])

  const edit = (change: (units: DraftUnit[]) => void) => {
    if (!layout) return
    const next = copyUnits(units)
    change(next)
    setDraft({ base: draft?.base ?? layout.version, units: next })
    setProblem(null)
    setNote(null)
  }

  const save = useMutation({
    mutationFn: (d: { base: number; units: DraftUnit[] }) =>
      api<{ layout: ShelfLayout }>('PUT', scope.kind === 'shop' ? '/api/shelves' : `/api/shows/${scope.showId}/shelves/layout`, { version: d.base, units: payload(d.units) }),
    onSuccess: (r) => {
      qc.setQueryData<ShowShelves>(key, (old) => (old ? { ...old, layout: r.layout } : { layout: r.layout, hasWins: false, typedSpots: [] }))
      setDraft(null)
      setSelected(null)
      setProblem(null)
      setNote('Shelves saved.')
      // On a show, a spot names a product: Review's suggestions and the "no shelves" note move.
      if (scope.kind === 'show') void invalidateSales(qc, ['shelves'])
    },
    onError: async (e, d) => {
      if (e instanceof ApiError && e.status === 409) {
        // Either someone saved in between (the version moved) or the change breaks the rule for
        // a show with wins; only the first loses this screen's edits, and only when asked.
        const fresh = await qc.fetchQuery({ queryKey: key, queryFn: () => fetchShelves(scope) }).catch(() => null)
        setProblem({ text: e.message, stale: fresh !== null && fresh.layout.version !== d.base })
      } else {
        setProblem({ text: e instanceof ApiError ? e.message : 'Could not save the shelves. Try again.', stale: false })
      }
    },
  })

  if (read.isPending) return <div className="blueprint"><p className="bp-empty">Loading the shelves…</p></div>
  if (read.isError || !layout) return <div className="blueprint"><p className="bp-error">{(read.error as Error | null)?.message ?? 'Could not load the shelves.'}</p></div>

  const dirty = draft !== null
  const isNewUnit = (u: DraftUnit) => !savedLetters.has(u.letter)
  const codeRemovable = (code: string) => !wins || !saved.has(code)
  const unitRemovable = (u: DraftUnit) => !wins || isNewUnit(u)
  const spotAddable = (u: DraftUnit, s: number) => spotCount(u) < MAX_UNIT_SPOTS && (!wins || isNewUnit(u) || s === u.shelves.length - 1)
  const pos = selected && units[selected.u]?.shelves[selected.s]?.[selected.i] ? selected : null

  const addUnit = () => {
    const letter = nextLetter(units)
    if (!letter) return
    edit((us) => us.push({ letter, shelves: [[{ ...EMPTY }, { ...EMPTY }, { ...EMPTY }, { ...EMPTY }]] }))
    setSelected(null)
  }
  const addSpot = (u: number, s: number) => {
    edit((us) => us[u].shelves[s].push({ ...EMPTY }))
    setSelected({ u, s, i: units[u].shelves[s].length })
  }
  const addShelf = (u: number) => {
    edit((us) => us[u].shelves.push([{ ...EMPTY }]))
    setSelected({ u, s: units[u].shelves.length, i: 0 })
  }
  const removeSpot = ({ u, s, i }: Pos) => {
    edit((us) => {
      us[u].shelves[s].splice(i, 1)
      // A shelf with no spot left goes too; a unit keeps at least one shelf.
      if (!us[u].shelves[s].length && us[u].shelves.length > 1) us[u].shelves.splice(s, 1)
      else if (!us[u].shelves[s].length) us[u].shelves[s].push({ ...EMPTY })
    })
    setSelected(null)
  }
  const removeBottomShelf = (u: number) => {
    edit((us) => void us[u].shelves.pop())
    setSelected(null)
  }
  const removeUnit = (u: number) => {
    edit((us) => void us.splice(u, 1))
    setSelected(null)
  }
  const moveUnit = (u: number, by: -1 | 1) => {
    edit((us) => {
      const [unit] = us.splice(u, 1)
      us.splice(u + by, 0, unit)
    })
    setSelected(null)
  }
  const setCell = ({ u, s, i }: Pos, cell: Cell) => edit((us) => void (us[u].shelves[s][i] = cell))
  const discard = () => {
    setDraft(null)
    setProblem(null)
    setSelected(null)
  }

  return (
    <div className="blueprint" data-testid="shelf-editor">
      <div className="bp-bar">
        <p className="bp-intro">{intro}</p>
        <div className="bp-actions">
          <span className={'bp-chip' + (dirty ? ' unsaved' : '')} data-testid="shelf-version">
            {dirty ? 'NOT SAVED' : `SAVED · V${layout.version}`}
          </span>
          {canEdit && (
            <>
              <button type="button" className="bp-btn" onClick={() => setCopying(true)} disabled={dirty} title={dirty ? 'Save or discard your changes first' : undefined}>
                Copy units…
              </button>
              <button type="button" className="bp-btn primary" onClick={addUnit} disabled={units.length >= MAX_UNITS}>
                <PlusIcon /> Add unit
              </button>
            </>
          )}
        </div>
      </div>

      {wins && (
        <p className="bp-note" role="status" data-testid="spots-fixed">
          <LockIcon size={18} />
          <span>
            <b>This show has wins, so its spots are fixed.</b>{' '}
            {typed === null ? "The laptops' clocks can't tell who typed what, so every spot with a product keeps it." : 'A spot a winner typed keeps its product.'} Spots can't be taken away or renumbered. You can still change counts, fill empty spots, and add spots at the end of a unit.
          </span>
        </p>
      )}

      <div className="bp-board">
        {units.length === 0 ? (
          <p className="bp-empty">{!canEdit ? 'No shelving units laid out.' : scope.kind === 'shop' ? 'No shelving units yet. Add a unit, or copy units from a show.' : 'No shelving units yet. Add a unit, or copy units from the shop’s shelves or another show.'}</p>
        ) : (
          <div className="bp-units">
            {units.map((unit, u) => {
              const codes = codesOf(unit)
              const placed = unit.shelves.flat().filter((c) => c.skuId !== null).length
              return (
                <section className="bp-unit" key={unit.letter} aria-label={`Unit ${unit.letter}`}>
                  <div className="bp-unit-head">
                    <span className="bp-letter" aria-hidden="true">
                      {unit.letter}
                    </span>
                    <span className="bp-unit-name">
                      <b>Unit {unit.letter}</b>
                      <span className="bp-meta">
                        {plural(unit.shelves.length, 'shelf', 'shelves')} · {plural(spotCount(unit), 'spot', 'spots')} · {placed} placed
                      </span>
                    </span>
                    {canEdit && (
                      <>
                        <button type="button" className="bp-icon-btn" aria-label={`More for unit ${unit.letter}`} aria-expanded={menu === unit.letter} onClick={() => setMenu(menu === unit.letter ? null : unit.letter)}>
                          <DotsIcon />
                        </button>
                        {menu === unit.letter && (
                          <ul className="bp-menu" role="menu" aria-label={`Unit ${unit.letter}`} onKeyDown={(e) => e.key === 'Escape' && setMenu(null)}>
                            {(
                              [
                                ['Move left', () => moveUnit(u, -1), u > 0, false],
                                ['Move right', () => moveUnit(u, 1), u < units.length - 1, false],
                                ['Remove the bottom shelf', () => removeBottomShelf(u), unit.shelves.length > 1 && unit.shelves[unit.shelves.length - 1].every((_, i) => codeRemovable(codes[unit.shelves.length - 1][i])), true],
                                [`Remove unit ${unit.letter}`, () => removeUnit(u), unitRemovable(unit), true],
                              ] as const
                            ).map(([label, act, ok, danger]) => (
                              <li key={label} role="none">
                                <button
                                  type="button"
                                  role="menuitem"
                                  className={danger ? 'danger' : undefined}
                                  disabled={!ok}
                                  onClick={() => {
                                    setMenu(null)
                                    act()
                                  }}
                                >
                                  {label}
                                </button>
                              </li>
                            ))}
                          </ul>
                        )}
                      </>
                    )}
                  </div>
                  <div className="bp-dim" aria-hidden="true">
                    <i className="tick" />
                    <i />
                    <span>{unit.shelves.map((row) => row.length).join(' · ')}</span>
                    <i />
                    <i className="tick" />
                  </div>
                  <div className="bp-cabinet">
                    {unit.shelves.map((row, s) => (
                      <div className="bp-shelf" key={s}>
                        <div className="bp-spots">
                          {row.map((cell, i) => (
                            <Spot
                              key={codes[s][i]}
                              code={codes[s][i]}
                              cell={cell}
                              fixed={productFixed(codes[s][i], saved, wins, typed)}
                              selected={pos?.u === u && pos.s === s && pos.i === i}
                              onSelect={canEdit ? () => setSelected({ u, s, i }) : undefined}
                            />
                          ))}
                          {canEdit && (
                            <span className="bp-add-spot">
                              <button type="button" className="bp-dashed" aria-label={`Add a spot to shelf ${s + 1} of unit ${unit.letter}`} disabled={!spotAddable(unit, s)} onClick={() => addSpot(u, s)}>
                                <PlusIcon />
                              </button>
                              <small aria-hidden="true">S{s + 1}</small>
                            </span>
                          )}
                        </div>
                        <div className="bp-plank" aria-hidden="true" />
                      </div>
                    ))}
                  </div>
                  {canEdit && (
                    <button type="button" className="bp-dashed bp-add-shelf" onClick={() => addShelf(u)} disabled={unit.shelves.length >= MAX_SHELVES || spotCount(unit) >= MAX_UNIT_SPOTS}>
                      + Add shelf at the bottom
                    </button>
                  )}
                </section>
              )
            })}
          </div>
        )}
      </div>

      {canEdit && pos && (
        <SpotPanel
          key={`${pos.u}-${pos.s}-${pos.i}`}
          code={codesOf(units[pos.u])[pos.s][pos.i]}
          where={`unit ${units[pos.u].letter}, shelf ${pos.s + 1}, ${ordinal(pos.i + 1)} from the left`}
          cell={units[pos.u].shelves[pos.s][pos.i]}
          fixed={productFixed(codesOf(units[pos.u])[pos.s][pos.i], saved, wins, typed)}
          unknownTyped={typed === null}
          removable={codeRemovable(codesOf(units[pos.u])[pos.s][pos.i])}
          skus={skus}
          onChange={(cell) => setCell(pos, cell)}
          onRemove={() => removeSpot(pos)}
          onClose={() => setSelected(null)}
        />
      )}

      {problem && (
        <p className="bp-error" role="alert" data-testid="shelf-problem">
          {problem.text}
          {problem.stale && (
            <button type="button" className="bp-btn" onClick={discard}>
              Load the saved shelves (drops your changes)
            </button>
          )}
        </p>
      )}
      {note && !dirty && (
        <p className="bp-hint" role="status">
          {note}
        </p>
      )}
      {canEdit && dirty && (
        <div className="bp-save">
          <p className="bp-hint">Your changes are not saved yet.</p>
          <button type="button" className="bp-btn" onClick={discard} disabled={save.isPending}>
            Discard changes
          </button>
          <button type="button" className="bp-btn primary" onClick={() => draft && save.mutate(draft)} disabled={save.isPending}>
            {save.isPending ? 'Saving…' : 'Save shelves'}
          </button>
        </div>
      )}

      <ul className="bp-legend" aria-label="Legend">
        <li>
          <span className="bp-swatch" />
          Product placed
        </li>
        <li>
          <span className="bp-swatch bp-vacant" />
          Empty spot
        </li>
        {canEdit && (
          <li>
            <span className="bp-swatch bp-sel" />
            Selected
          </li>
        )}
        <li>
          <span className="bp-swatch bp-retired" />
          Product no longer in use
        </li>
        {wins && (
          <li>
            <LockIcon size={14} />
            {typed === null ? 'Product fixed for this show' : 'A winner typed it: product fixed'}
          </li>
        )}
      </ul>

      {copying && (
        <CopyUnits
          target={scope}
          targetLetters={units.map((u) => u.letter)}
          onClose={() => setCopying(false)}
          onDone={(next, moved) => {
            qc.setQueryData<ShowShelves>(key, (old) => (old ? { ...old, layout: next } : { layout: next, hasWins: false, typedSpots: [] }))
            if (scope.kind === 'show') void invalidateSales(qc, ['shelves'])
            setCopying(false)
            setSelected(null)
            setNote(`Copied ${plural(moved.length, 'unit', 'units')}: ${moved.map((m) => (m.from === m.to ? m.to : `${m.from} → ${m.to}`)).join(', ')}.`)
          }}
        />
      )}
    </div>
  )
}

function Spot({ code, cell, fixed, selected, onSelect }: { code: string; cell: Cell; fixed: boolean; selected: boolean; onSelect?: () => void }) {
  const empty = cell.skuId === null
  const retired = !empty && !cell.inUse
  const label = empty ? `${code}: empty${onSelect ? ', add a product' : ''}` : `${code}: ${cell.name}${retired ? ', no longer in use' : ''}${cell.quantity === null ? '' : `, ${cell.quantity} on the spot`}${fixed ? ', product fixed' : ''}`
  const className = 'bp-spot' + (empty ? ' bp-vacant' : retired ? ' bp-retired' : '')
  const body = empty ? (
    <>
      <span className="bp-code">{code}</span>
      {onSelect && <PlusIcon />}
      {onSelect && <span className="bp-add-label">Add product</span>}
    </>
  ) : (
    <>
      <span className="bp-code">
        {code}
        {fixed && <LockIcon size={12} />}
      </span>
      <span className="bp-name">{cell.name}</span>
      <span className="bp-foot">
        <span className="bp-sku">{cell.code}</span>
        <span className={'bp-count' + (!retired && cell.quantity === null ? ' bp-nocount' : '')}>{retired ? 'Not in use' : cell.quantity === null ? '—' : `×${cell.quantity}`}</span>
      </span>
    </>
  )
  return onSelect ? (
    <button type="button" className={className} aria-label={label} aria-pressed={selected} onClick={onSelect}>
      {body}
    </button>
  ) : (
    <div className={className} role="group" aria-label={label}>
      {body}
    </div>
  )
}

type PickableSku = { id: number; code: string; name: string; productName: string; available: number; active?: boolean }

function SpotPanel({
  code,
  where,
  cell,
  fixed,
  unknownTyped,
  removable,
  skus,
  onChange,
  onRemove,
  onClose,
}: {
  code: string
  where: string
  cell: Cell
  fixed: boolean
  unknownTyped: boolean
  removable: boolean
  skus: PickableSku[]
  onChange: (cell: Cell) => void
  onRemove: () => void
  onClose: () => void
}) {
  // A product no longer in use may stay where it is, but is never offered for a spot.
  const offered = skus.filter((s) => s.active !== false || s.id === cell.skuId)
  const pick = (id: string) => {
    const sku = offered.find((s) => String(s.id) === id)
    if (!sku) return onChange({ ...EMPTY })
    if (sku.id === cell.skuId) return
    onChange({ skuId: sku.id, quantity: null, code: sku.code, name: `${sku.productName} ${sku.name}`.trim(), inUse: true })
  }
  const setCount = (n: number | null) => onChange({ ...cell, quantity: n === null ? null : Math.max(0, Math.min(MAX_QUANTITY, n)) })
  const empty = cell.skuId === null
  return (
    <section className="bp-panel" aria-labelledby="bp-spot-title" data-testid="spot-panel">
      <div className="bp-col main">
        <h3 id="bp-spot-title">
          Spot <code>{code}</code> <small>· {where}</small>
        </h3>
        {fixed && (
          <p className="bp-note small">{unknownTyped ? `The laptops' clocks can't tell who typed what, so ${code} keeps its product for this show.` : `A winner typed ${code}, so its product is fixed for this show.`} Its count can still change.</p>
        )}
        {fixed ? (
          <p className="bp-fixed-product">{cell.name}</p>
        ) : (
          <>
            <span className="bp-label">Product on this spot</span>
            <SkuPicker skus={offered} value={empty ? '' : String(cell.skuId)} onChange={pick} label={`Product on spot ${code}`} />
          </>
        )}
      </div>
      <div className="bp-col count">
        <span className="bp-label" id="bp-count-label">
          How many are on {code}
        </span>
        <div className="bp-stepper" role="group" aria-labelledby="bp-count-label">
          <button type="button" aria-label="One fewer" disabled={empty || !cell.quantity} onClick={() => setCount((cell.quantity ?? 0) - 1)}>
            −
          </button>
          <input
            type="number"
            inputMode="numeric"
            min={0}
            max={MAX_QUANTITY}
            aria-label={`How many are on ${code}`}
            placeholder="—"
            disabled={empty}
            value={cell.quantity ?? ''}
            onChange={(e) => setCount(e.target.value === '' ? null : Math.trunc(Number(e.target.value)))}
          />
          <button type="button" aria-label="One more" disabled={empty || (cell.quantity ?? 0) >= MAX_QUANTITY} onClick={() => setCount((cell.quantity ?? 0) + 1)}>
            +
          </button>
        </div>
        <p className="bp-hint">{empty ? 'Choose a product first.' : `During the show the board counts this down each time a winner types ${code} in chat. Leave it empty to not count this spot.`}</p>
      </div>
      <div className="bp-col actions">
        <button type="button" className="bp-btn" disabled={empty || fixed} onClick={() => onChange({ ...EMPTY })}>
          Empty this spot
        </button>
        <button type="button" className="bp-btn danger" disabled={!removable} onClick={onRemove} title={removable ? undefined : 'A spot of a show with wins stays: numbers never shift'}>
          Remove this spot
        </button>
        <button type="button" className="bp-btn" onClick={onClose}>
          Done
        </button>
      </div>
    </section>
  )
}

const ordinal = (n: number) => (n === 1 ? 'first' : n === 2 ? 'second' : n === 3 ? 'third' : `${n}th`)

function PlusIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
      <path d="M8 3v10M3 8h10" />
    </svg>
  )
}
function DotsIcon() {
  return (
    <svg width="18" height="4" viewBox="0 0 18 4" fill="currentColor" aria-hidden="true">
      <circle cx="2" cy="2" r="1.8" />
      <circle cx="9" cy="2" r="1.8" />
      <circle cx="16" cy="2" r="1.8" />
    </svg>
  )
}
function LockIcon({ size }: { size: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
      <rect x="3" y="7" width="10" height="7" rx="1.5" />
      <path d="M5 7V5a3 3 0 0 1 6 0v2" />
    </svg>
  )
}
