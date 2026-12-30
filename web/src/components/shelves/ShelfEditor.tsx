import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import { Link, useSearchParams } from 'react-router'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError, api, apiGet, type Product } from '../../lib/api'
import { plural } from '../../lib/format'
import { invalidateShelves } from '../../lib/invalidate'
import { searchSkus } from '../../lib/skuSearch'
import {
  EMPTY,
  MAX_QUANTITY,
  MAX_SHELVES,
  MAX_UNITS,
  MAX_UNIT_SPOTS,
  SHELVES_KEY,
  codesOf,
  draftOf,
  fetchShopShelves,
  nextLetter,
  payload,
  onNowWords,
  picksAsked,
  spotCount,
  stockWords,
  type Cell,
  type DraftUnit,
  type PicksAsked,
  type ShelfLayout,
  type ShopShelves,
} from '../../lib/shelves'
import { Modal } from '../Modal'
import { PicksMoved } from './PicksMoved'
import { CopyUnits } from './CopyUnits'
import { ShelfBoard } from './ShelfBoard'
import '../../styles/shelves.css'

type Pos = { u: number; s: number; i: number }
type Problem = { text: string; stale: boolean }
type PickableSku = { id: number; code: string; name: string; productName: string; available: number; active?: boolean; aliases?: { alias: string }[] }

const copyUnits = (units: DraftUnit[]): DraftUnit[] => units.map((u) => ({ letter: u.letter, shelves: u.shelves.map((row) => row.map((c) => ({ ...c }))) }))
const skuTitle = (s: { productName: string; name: string }) => `${s.productName} ${s.name}`.trim()

/**
 * Catalog › Shelves: the shop's shelving units, drawn as the approved "night blueprint" design.
 * Every show uses this one layout until a person changes it; a show on now takes a save at once
 * and a show that is over keeps what it had (api/app/services/shelf_layouts.py). Lettered
 * cabinets stand side by side, each a stack of shelves whose spots number on from the top shelf
 * down. Edits stay on screen until "Save shelves"; a save names the version it read (409 when
 * someone saved in between). Shelves always save, wins or not (Javier's call, 2026-12-04); when a
 * save would change a winner's pick in a show on now, the server writes nothing and lists those
 * picks (`picksAsked`), and the person saves anyway (sending them back) or goes back.
 */
export function ShelfEditor({ canEdit }: { canEdit: boolean }) {
  const qc = useQueryClient()
  const read = useQuery({ queryKey: SHELVES_KEY, queryFn: fetchShopShelves })
  const products = useQuery({ queryKey: ['products'], queryFn: () => apiGet<{ products: Product[] }>('/api/products'), enabled: canEdit })
  const [draft, setDraft] = useState<{ base: number; units: DraftUnit[] } | null>(null)
  const [selected, setSelected] = useState<Pos | null>(null)
  const [menu, setMenu] = useState<string | null>(null)
  const [problem, setProblem] = useState<Problem | null>(null)
  const [copying, setCopying] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  const [dragging, setDragging] = useState<number | null>(null)
  const [dropAt, setDropAt] = useState<number | null>(null)
  const [refocus, setRefocus] = useState<string | null>(null)
  const [asking, setAsking] = useState<PicksAsked | null>(null)
  // The live board, full screen over the page (?board=1, so a reload keeps it open).
  const [params, setParams] = useSearchParams()
  const boardOpen = params.get('board') === '1'
  const board = useRef<HTMLElement>(null)
  // This page itself, full screen: the same shelves, still editable, without the app's menu.
  const [full, setFull] = useState(false)
  const root = useRef<HTMLDivElement>(null)

  const layout = read.data?.layout
  const wins = read.data?.hasWins ?? false
  const live = read.data?.liveWithWins ?? []
  const onNow = read.data?.onNow ?? []
  const units = useMemo(() => draft?.units ?? (layout ? draftOf(layout) : []), [draft, layout])
  const skus = useMemo<PickableSku[]>(
    () => (products.data?.products ?? []).flatMap((p) => p.skus.map((s) => ({ ...s, productName: p.name, active: s.active !== false && p.active }))),
    [products.data],
  )

  // A unit moved with the keyboard keeps the focus on its grip.
  useEffect(() => {
    if (!refocus) return
    board.current?.querySelector<HTMLButtonElement>(`[data-grip="${refocus}"]`)?.focus()
    setRefocus(null)
  }, [refocus, units])

  useEffect(() => {
    if (!full) return
    // The browser left its own full screen (Escape, F11): the page goes back too.
    const onChange = () => {
      if (!document.fullscreenElement) setFull(false)
    }
    // Where the browser has none (iPhone) the page covers the window instead, and Escape is ours,
    // unless something open on top of the shelves takes it.
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented || document.fullscreenElement) return
      if (root.current?.querySelector('[aria-modal="true"]')) return
      setFull(false)
    }
    document.addEventListener('fullscreenchange', onChange)
    window.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('fullscreenchange', onChange)
      window.removeEventListener('keydown', onKey)
    }
  }, [full])

  const toggleFull = () => {
    if (full) {
      if (document.fullscreenElement) void document.exitFullscreen?.().catch(() => undefined)
    } else {
      root.current?.requestFullscreen?.().catch(() => undefined)
    }
    setFull(!full)
  }

  const edit = (change: (units: DraftUnit[]) => void) => {
    if (!layout) return
    const next = copyUnits(units)
    change(next)
    setDraft({ base: draft?.base ?? layout.version, units: next })
    setProblem(null)
    setNote(null)
  }

  const save = useMutation({
    // `acknowledged`: the picks the person was shown and saved anyway; none at first.
    mutationFn: (d: { base: number; units: DraftUnit[]; acknowledged?: string[] }) =>
      api<{ layout: ShelfLayout }>('PUT', '/api/shelves', { version: d.base, units: payload(d.units), acknowledged: d.acknowledged ?? [] }),
    onSuccess: (r) => {
      qc.setQueryData<ShopShelves>(SHELVES_KEY, (old) => (old ? { ...old, layout: r.layout } : old))
      setDraft(null)
      setSelected(null)
      setProblem(null)
      setNote(live.length ? 'Shelves saved. The show on now uses them too.' : 'Shelves saved. Every show uses them from now on.')
      // The shows on now took the change: their "no shelves" note and Review's suggestions move.
      void invalidateShelves(qc)
    },
    onError: async (e, d) => {
      // The save changes winners' picks: nothing was written, the person is asked.
      const asked = picksAsked(e)
      if (asked) {
        setAsking(asked)
        return
      }
      if (e instanceof ApiError && e.status === 409) {
        // Someone saved in between: this screen's edits go only when the person asks.
        const fresh = await qc.fetchQuery({ queryKey: SHELVES_KEY, queryFn: fetchShopShelves }).catch(() => null)
        setProblem({ text: e.message, stale: fresh !== null && fresh.layout.version !== d.base })
      } else {
        setProblem({ text: e instanceof ApiError ? e.message : 'Could not save the shelves. Try again.', stale: false })
      }
    },
  })

  const dirty = draft !== null
  // Every save goes to the server, which says first if it changes a winner's pick (Javier's call,
  // 2026-12-04: warn, then save).
  const trySave = () => {
    if (draft) save.mutate({ base: draft.base, units: draft.units })
  }
  const discard = () => {
    setDraft(null)
    setProblem(null)
    setSelected(null)
  }

  const head = (
    <header className="bp-head">
      <div className="bp-title">
        <nav aria-label="Breadcrumb" className="bp-crumbs">
          <Link to="/app/inventory">Inventory</Link> <span aria-hidden="true">›</span> Shelves
        </nav>
        <h1>Shelving units</h1>
        <p className="bp-intro">The shop&apos;s layout. Every show uses it until it is changed here: a show on now takes a change at once, and a show that is over keeps what it had.</p>
      </div>
      {layout && (
        <div className="bp-actions">
          <span className={'bp-chip' + (dirty ? ' unsaved' : '')} data-testid="shelf-version">
            {dirty ? 'NOT SAVED' : `SAVED · V${layout.version}`}
          </span>
          <button type="button" className="bp-btn" onClick={toggleFull}>
            <FullScreenIcon exit={full} />
            {full ? 'Exit full screen' : 'Enter full screen'}
          </button>
          {onNow.length > 0 && (
            <button type="button" className="bp-btn" onClick={() => setParams({ board: '1' })}>
              <FullScreenIcon />
              Full-screen board
            </button>
          )}
          {canEdit && dirty && (
            <button type="button" className="bp-btn" onClick={discard} disabled={save.isPending}>
              Discard changes
            </button>
          )}
          {canEdit && (
            <>
              <button type="button" className="bp-btn" onClick={() => setCopying(true)} disabled={dirty} title={dirty ? 'Save or discard your changes first' : undefined}>
                Copy units…
              </button>
              <button type="button" className="bp-btn primary" onClick={() => addUnit()} disabled={units.length >= MAX_UNITS}>
                + Add unit
              </button>
            </>
          )}
        </div>
      )}
    </header>
  )

  if (read.isPending || read.isError || !layout) {
    return (
      <div className={'blueprint' + (full ? ' bp-full' : '')} ref={root} data-testid="shelf-editor">
        {head}
        {read.isPending ? <p className="bp-empty">Loading the shelves…</p> : <p className="bp-error">{(read.error as Error | null)?.message ?? 'Could not load the shelves.'}</p>}
      </div>
    )
  }

  const spotAddable = (u: DraftUnit) => spotCount(u) < MAX_UNIT_SPOTS
  const pos = selected && units[selected.u]?.shelves[selected.s]?.[selected.i] ? selected : null

  function addUnit() {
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
  // A unit's letter is its name: moving it on screen never changes a code.
  const moveUnit = (from: number, to: number) => {
    if (from === to || to < 0 || to >= units.length) return
    const letter = units[from].letter
    edit((us) => {
      const [unit] = us.splice(from, 1)
      us.splice(to, 0, unit)
    })
    setSelected(null)
    setNote(`Unit ${letter} moved to place ${to + 1} of ${units.length}.`)
  }
  const onGripKey = (e: KeyboardEvent<HTMLButtonElement>, u: number) => {
    const to = e.key === 'ArrowLeft' ? u - 1 : e.key === 'ArrowRight' ? u + 1 : null
    if (to === null) return
    e.preventDefault()
    if (to < 0 || to >= units.length) return
    moveUnit(u, to)
    setRefocus(units[u].letter)
  }
  const setCell = ({ u, s, i }: Pos, cell: Cell) => edit((us) => void (us[u].shelves[s][i] = cell))
  const dropEnd = () => {
    setDragging(null)
    setDropAt(null)
  }

  const names = live.join(' and ')
  const many = live.length > 1
  const spot = pos ? { code: codesOf(units[pos.u])[pos.s][pos.i], unit: units[pos.u], ...pos } : null

  return (
    <div className={'blueprint' + (full ? ' bp-full' : '')} ref={root} data-testid="shelf-editor">
      {head}

      {wins && (
        <div className="bp-note" role="status" data-testid="live-wins">
          <span>
            <b>
              {names || 'A show on now'} {many ? 'are' : 'is'} on now and {many ? 'have' : 'has'} wins.
            </b>{' '}
            Winners&apos; picks are read against these shelves after the show. If a save changes a spot a winner typed, you&apos;ll see which picks it changes before it saves.
          </span>
        </div>
      )}

      <section className="bp-board" aria-label="Shelving units" ref={board}>
        {units.length === 0 ? (
          <p className="bp-empty">{canEdit ? 'No shelving units yet. Add a unit, or copy units from a show.' : 'No shelving units laid out.'}</p>
        ) : (
          <div className="bp-units">
            {units.map((unit, u) => {
              const codes = codesOf(unit)
              const placed = unit.shelves.flat().filter((c) => c.skuId !== null).length
              return (
                <section
                  className={'bp-unit' + (dragging === u ? ' dragging' : '') + (dropAt === u && dragging !== u ? ' drop-target' : '')}
                  key={unit.letter}
                  aria-label={`Unit ${unit.letter}`}
                  onDragOver={(e) => {
                    if (dragging === null) return
                    e.preventDefault()
                    e.dataTransfer.dropEffect = 'move'
                    if (dropAt !== u) setDropAt(u)
                  }}
                  onDrop={(e) => {
                    e.preventDefault()
                    if (dragging !== null) moveUnit(dragging, u)
                    dropEnd()
                  }}
                >
                  <div className="bp-unit-head">
                    {canEdit && (
                      <button
                        type="button"
                        className="bp-grip"
                        draggable
                        data-grip={unit.letter}
                        aria-label={`Move unit ${unit.letter}: drag it, or use the left and right arrow keys`}
                        onDragStart={(e) => {
                          setDragging(u)
                          setMenu(null)
                          e.dataTransfer.effectAllowed = 'move'
                          e.dataTransfer.setData('text/plain', unit.letter)
                          const whole = e.currentTarget.closest('section')
                          if (whole) e.dataTransfer.setDragImage(whole, 40, 24)
                        }}
                        onDragEnd={dropEnd}
                        onKeyDown={(e) => onGripKey(e, u)}
                      >
                        <GripIcon />
                      </button>
                    )}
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
                          <ul
                            className="bp-menu"
                            role="menu"
                            aria-label={`Unit ${unit.letter}`}
                            onKeyDown={(e) => {
                              if (e.key !== 'Escape') return
                              e.preventDefault()
                              setMenu(null)
                            }}
                          >
                            {(
                              [
                                ['Move left', () => moveUnit(u, u - 1), u > 0, false],
                                ['Move right', () => moveUnit(u, u + 1), u < units.length - 1, false],
                                ['Remove the bottom shelf', () => removeBottomShelf(u), unit.shelves.length > 1, true],
                                [`Remove unit ${unit.letter}`, () => removeUnit(u), true, true],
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
                  <div className={'bp-dim' + (canEdit ? '' : ' bare')} aria-hidden="true">
                    <i className="tick" />
                    <i />
                    <span>{unit.shelves.map((row) => row.length).join(' · ')}</span>
                    <i />
                    <i className="tick" />
                  </div>
                  <div className="bp-cabinet-wrap">
                    <div className="bp-cabinet">
                      {unit.shelves.map((row, s) => (
                        <div className="bp-shelf" key={s}>
                          <div className="bp-spots">
                            {row.map((cell, i) => (
                              <Spot
                                key={codes[s][i]}
                                code={codes[s][i]}
                                cell={cell}
                                selected={pos?.u === u && pos.s === s && pos.i === i}
                                onSelect={canEdit ? () => setSelected({ u, s, i }) : undefined}
                              />
                            ))}
                            {canEdit && (
                              <span className="bp-add-spot">
                                <button type="button" className="bp-dashed" aria-label={`Add a spot to shelf ${s + 1} of unit ${unit.letter}`} disabled={!spotAddable(unit)} onClick={() => addSpot(u, s)}>
                                  <PlusIcon size={14} />
                                </button>
                                <small aria-hidden="true">S{s + 1}</small>
                              </span>
                            )}
                          </div>
                          <div className="bp-plank" aria-hidden="true" />
                        </div>
                      ))}
                    </div>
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
      </section>

      {canEdit && (
        <SpotPanel
          key={spot ? `${spot.u}-${spot.s}-${spot.i}` : 'none'}
          spot={
            spot && {
              code: spot.code,
              where: `unit ${spot.unit.letter}, shelf ${spot.s + 1}, ${ordinal(spot.i + 1)} from the left`,
              cell: spot.unit.shelves[spot.s][spot.i],
            }
          }
          skus={skus}
          dirty={dirty}
          saving={save.isPending}
          onChange={(cell) => pos && setCell(pos, cell)}
          onRemove={() => pos && removeSpot(pos)}
          onSave={trySave}
        />
      )}

      {boardOpen && <ShelfBoard onExit={() => setParams({})} />}

      {asking && (
        <Modal
          title="Change what winners picked?"
          sub={
            <>
              {onNowWords(asking)}. Winners&apos; picks are read against these shelves after the show, so saving changes {asking.picksMoved.length === 1 ? 'this pick' : 'these picks'}:
            </>
          }
          onClose={() => setAsking(null)}
          className="bp-dialog"
          footer={
            <>
              <button type="button" className="bp-btn" onClick={() => setAsking(null)}>
                Go back
              </button>
              <button
                type="button"
                className="bp-btn primary"
                onClick={() => {
                  setAsking(null)
                  // Only what was shown: a save that changes anything else is asked about again.
                  if (draft) save.mutate({ base: draft.base, units: draft.units, acknowledged: asking.picksMoved.map((m) => m.key) })
                }}
              >
                Save anyway
              </button>
            </>
          }
        >
          <div className="bp-dialog-body">
            <PicksMoved asked={asking} />
          </div>
        </Modal>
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
      <p className={note ? 'bp-hint' : 'sr-only'} role="status">
        {note}
      </p>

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
      </ul>

      {copying && (
        <CopyUnits
          current={layout}
          onClose={() => setCopying(false)}
          onDone={(next, moved) => {
            qc.setQueryData<ShopShelves>(SHELVES_KEY, (old) => (old ? { ...old, layout: next } : old))
            void invalidateShelves(qc)
            setCopying(false)
            setSelected(null)
            setNote(`Copied ${plural(moved.length, 'unit', 'units')}: ${moved.map((m) => (m.from === m.to ? m.to : `${m.from} → ${m.to}`)).join(', ')}.`)
          }}
        />
      )}
    </div>
  )
}

function Spot({ code, cell, selected, onSelect }: { code: string; cell: Cell; selected: boolean; onSelect?: () => void }) {
  const empty = cell.skuId === null
  const retired = !empty && !cell.inUse
  const label = empty ? `${code}: empty${onSelect ? ', add a product' : ''}` : `${code}: ${cell.name}${retired ? ', no longer in use' : ''}${cell.quantity === null ? '' : `, ${cell.quantity} on the spot`}`
  const className = 'bp-spot' + (empty ? ' bp-vacant' : retired ? ' bp-retired' : '')
  const body = empty ? (
    <>
      <span className="bp-code">{code}</span>
      {onSelect && <PlusIcon size={18} />}
      {onSelect && <span className="bp-add-label">Add product</span>}
    </>
  ) : (
    <>
      <span className="bp-code">{code}</span>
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

type PanelSpot = { code: string; where: string; cell: Cell }

/**
 * The selected spot, under the board: its product (a search with the matches listed, each with
 * its stock), how many are on it, and the board's own save. Shown with nothing chosen too, so
 * "Save shelves" is always in the same place.
 */
function SpotPanel({
  spot,
  skus,
  dirty,
  saving,
  onChange,
  onRemove,
  onSave,
}: {
  spot: PanelSpot | null
  skus: PickableSku[]
  dirty: boolean
  saving: boolean
  onChange: (cell: Cell) => void
  onRemove: () => void
  onSave: () => void
}) {
  const saveButton = (
    <button type="button" className="bp-btn primary" onClick={onSave} disabled={!dirty || saving}>
      {saving ? 'Saving…' : 'Save shelves'}
    </button>
  )
  if (!spot) {
    return (
      <section className="bp-panel" aria-labelledby="bp-spot-title" data-testid="spot-panel">
        <div className="bp-col main">
          <h2 id="bp-spot-title">Choose a spot</h2>
          <p className="bp-hint">Pick a spot on a shelf to put a product on it and say how many are there. Changes stay on this screen until you save them.</p>
        </div>
        <div className="bp-col actions">{saveButton}</div>
      </section>
    )
  }
  const { code, where, cell } = spot
  const empty = cell.skuId === null
  const setCount = (n: number | null) => onChange({ ...cell, quantity: n === null ? null : Math.max(0, Math.min(MAX_QUANTITY, n)) })
  return (
    <section className="bp-panel" aria-labelledby="bp-spot-title" data-testid="spot-panel">
      <div className="bp-col main">
        <h2 id="bp-spot-title">
          Spot <code>{code}</code> <small>· {where}</small>
        </h2>
        <ProductSearch code={code} cell={cell} skus={skus} onChange={onChange} />
      </div>
      <div className="bp-col count">
        <span className="bp-label bp-count-label" id="bp-count-label">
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
        <p className="bp-hint">{empty ? 'Choose a product first.' : `How many you put on ${code}. Leave it empty to not count this spot.`}</p>
      </div>
      <div className="bp-col actions">
        {empty ? (
          <button type="button" className="bp-btn danger" onClick={onRemove}>
            Remove this spot
          </button>
        ) : (
          <button type="button" className="bp-btn danger" onClick={() => onChange({ ...EMPTY })}>
            Empty this spot
          </button>
        )}
        {saveButton}
      </div>
    </section>
  )
}

/**
 * The spot's product: type to search, the best matches listed with their stock, the spot's own
 * product marked. A product no longer in use may stay where it is, but is never offered.
 */
function ProductSearch({ code, cell, skus, onChange }: { code: string; cell: Cell; skus: PickableSku[]; onChange: (cell: Cell) => void }) {
  const id = useId()
  const [query, setQuery] = useState('')
  const list = useRef<HTMLDivElement>(null)
  const offered = skus.filter((s) => s.active !== false)
  const own = cell.skuId === null ? undefined : skus.find((s) => s.id === cell.skuId)
  const typed = query.trim() !== ''
  const hits = typed ? searchSkus(offered, query, 6).hits : own ? [own] : []
  const pick = (s: PickableSku) => {
    setQuery('')
    if (s.id !== cell.skuId) onChange({ skuId: s.id, quantity: null, code: s.code, name: skuTitle(s), inUse: true })
  }
  // Arrow keys walk from the box into the matches and between them.
  const step = (e: KeyboardEvent<HTMLElement>, from: number) => {
    const options = [...(list.current?.querySelectorAll<HTMLButtonElement>('[role="option"]') ?? [])]
    const to = e.key === 'ArrowDown' ? from + 1 : e.key === 'ArrowUp' ? from - 1 : null
    if (to === null) return
    e.preventDefault()
    if (to < 0) document.getElementById(`${id}-q`)?.focus()
    else options[Math.min(to, options.length - 1)]?.focus()
  }
  // The spot's own product when it is not offered (no longer in use) or not loaded yet.
  const standing = cell.skuId !== null && !own && !typed

  return (
    <>
      <label htmlFor={`${id}-q`} className="bp-label">
        Product on this spot
      </label>
      <input
        id={`${id}-q`}
        className="bp-search"
        type="search"
        autoComplete="off"
        placeholder="Search by name or code"
        value={query}
        aria-controls={`${id}-list`}
        onChange={(e) => setQuery(e.target.value)}
        onKeyDown={(e) => step(e, -1)}
      />
      {(hits.length > 0 || standing) && (
        <div role="listbox" id={`${id}-list`} aria-label={`Products for ${code}`} className="bp-results" ref={list}>
          {standing && (
            <div role="option" aria-selected="true" aria-disabled="true" className="bp-option">
              <span className="grow">
                <b>{cell.name}</b>
                <span className="mono">{cell.code}</span>
              </span>
              <span className="bp-stock">{cell.inUse ? '' : 'Not in use'}</span>
            </div>
          )}
          {hits.map((s, n) => (
            <button
              type="button"
              role="option"
              aria-selected={s.id === cell.skuId}
              className="bp-option"
              key={s.id}
              onClick={() => pick(s)}
              onKeyDown={(e) => step(e, n)}
            >
              <span className="grow">
                <b>{skuTitle(s)}</b>
                <span className="mono">{s.code}</span>
              </span>
              <span className="bp-stock">{s.active === false ? 'Not in use' : stockWords(s.available)}</span>
            </button>
          ))}
        </div>
      )}
      {typed && hits.length === 0 && <p className="bp-hint">No product in use matches “{query.trim()}”.</p>}
      {!typed && cell.skuId === null && <p className="bp-hint">Type part of a product&apos;s name or its code.</p>}
    </>
  )
}

const ordinal = (n: number) => (n === 1 ? 'first' : n === 2 ? 'second' : n === 3 ? 'third' : `${n}th`)

function PlusIcon({ size }: { size: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={size > 14 ? 1.6 : 1.8} aria-hidden="true">
      <path d="M8 3v10M3 8h10" />
    </svg>
  )
}
function FullScreenIcon({ exit = false }: { exit?: boolean }) {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
      <path d={exit ? 'M6 2v4H2M10 2v4h4M6 14v-4H2M10 14v-4h4' : 'M2 6V2h4M14 6V2h-4M2 10v4h4M14 10v4h-4'} />
    </svg>
  )
}

function GripIcon() {
  return (
    <svg width="10" height="16" viewBox="0 0 10 16" fill="currentColor" aria-hidden="true">
      <circle cx="2" cy="3" r="1.4" />
      <circle cx="8" cy="3" r="1.4" />
      <circle cx="2" cy="8" r="1.4" />
      <circle cx="8" cy="8" r="1.4" />
      <circle cx="2" cy="13" r="1.4" />
      <circle cx="8" cy="13" r="1.4" />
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
