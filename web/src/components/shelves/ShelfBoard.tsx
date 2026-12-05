import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { plural } from '../../lib/format'
import { BOARD_EVERY_MS, BOARD_KEY, fetchBoards, leftOf, leftOnUnit, type LiveBoard, type SpotLeft } from '../../lib/shelves'

/**
 * The live board (the approved "LiveBoard" frame, Javier's call 2026-12-04: each spot says how
 * many are left). Full screen over the Shelves page while a show is on now: every spot's count
 * goes down as winners type it in chat after their win (api/app/services/shelf_layouts.py
 * `board`). Not confirmed, and nothing on it moves stock.
 */
export function ShelfBoard({ onExit }: { onExit: () => void }) {
  const q = useQuery({ queryKey: BOARD_KEY, queryFn: fetchBoards, refetchInterval: BOARD_EVERY_MS })
  const root = useRef<HTMLDivElement>(null)
  const exit = useRef<HTMLButtonElement>(null)
  const [now, setNow] = useState(() => Date.now())
  // The latest onExit, read by the key handler, so the board is set up once.
  const leaveTo = useRef(onExit)
  useEffect(() => {
    leaveTo.current = onExit
  }, [onExit])

  useEffect(() => {
    exit.current?.focus()
    // The browser's own full screen when it allows it (it needs the click that opened the board).
    root.current?.requestFullscreen?.().catch(() => undefined)
    const tick = window.setInterval(() => setNow(Date.now()), 1_000)
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !document.fullscreenElement) leaveTo.current()
    }
    window.addEventListener('keydown', onKey)
    return () => {
      window.clearInterval(tick)
      window.removeEventListener('keydown', onKey)
    }
  }, [])

  const leave = () => {
    if (document.fullscreenElement) void document.exitFullscreen?.().catch(() => undefined)
    onExit()
  }

  const boards = q.data ?? []
  const cells = boards.flatMap((b) => b.layout.units.flatMap((u) => u.shelves.flat().map((s) => leftOf(s, b.picked[s.spot] ?? 0, b.unread))))
  const tally = (kind: SpotLeft['kind']) => cells.filter((c) => c.kind === kind).length
  const seconds = q.dataUpdatedAt ? Math.max(0, Math.round((now - q.dataUpdatedAt) / 1000)) : null
  const title = boards.length === 1 ? boards[0].show : boards.length > 1 ? 'Shows on now' : 'Shelves'

  return (
    <div className="blueprint bp-live" ref={root} role="dialog" aria-modal="true" aria-label="Live shelves board" data-testid="shelf-board">
      <header className="bp-live-head">
        <div className="bp-live-title">
          <span className="bp-live-pill">
            <i aria-hidden="true" />
            LIVE
          </span>
          <div>
            <h1>{title}</h1>
            <p>Counts go down as winners type a spot in chat after their win. Not confirmed yet; nothing here moves stock.</p>
          </div>
        </div>
        <div className="bp-live-actions">
          {seconds !== null && <span className="bp-live-age">{seconds < 60 ? `UPDATED ${seconds} S AGO` : `UPDATED ${Math.round(seconds / 60)} MIN AGO`}</span>}
          {/* A board that stops counting mid-show must say so, not keep old numbers quietly. */}
          {q.isError && q.data && (
            <span className="bp-tally over" role="alert">
              NOT UPDATING: these counts are old
            </span>
          )}
          {[
            ['low', tally('low')],
            ['gone', tally('gone')],
            ['over', tally('over')],
          ].map(([kind, n]) =>
            n ? (
              <span className={`bp-tally ${kind}`} key={kind}>
                {n} {kind}
              </span>
            ) : null,
          )}
          <button type="button" className="bp-btn" ref={exit} onClick={leave}>
            Exit full screen
          </button>
        </div>
      </header>

      {q.isPending ? (
        <p className="bp-empty">Loading the shelves…</p>
      ) : q.isError && !q.data ? (
        <p className="bp-error" role="alert">
          {(q.error as Error).message}
        </p>
      ) : !boards.length ? (
        <p className="bp-empty">No show is on now. The board counts the shelves down while one is.</p>
      ) : (
        boards.map((b) => <Board key={b.showId} board={b} named={boards.length > 1} />)
      )}

      <ul className="bp-legend" aria-label="What the colours say">
        <li>
          <span className="bp-swatch" aria-hidden="true" />
          Plenty left
        </li>
        <li>
          <span className="bp-swatch bp-low" aria-hidden="true" />
          Low: 2 or fewer
        </li>
        <li>
          <span className="bp-swatch bp-gone" aria-hidden="true" />
          Gone
        </li>
        <li>
          <span className="bp-swatch bp-over" aria-hidden="true" />
          Over: more picks than were put there
        </li>
        <li>
          <span className="bp-dash" aria-hidden="true">
            —
          </span>
          Not counted: no count set
        </li>
      </ul>
    </div>
  )
}

function Board({ board, named }: { board: LiveBoard; named: boolean }) {
  return (
    <section aria-label={named ? board.show : 'Shelving units, live'}>
      {named && <h2 className="bp-live-show">{board.show}</h2>}
      {board.unread && (
        <p className="bp-note small" role="status">
          A laptop&apos;s clock is out, so who typed what can&apos;t be told: the counts are not taken down for this show.
        </p>
      )}
      {!board.layout.units.length ? (
        <p className="bp-empty">No shelving units laid out.</p>
      ) : (
        <div className="bp-board">
          <div className="bp-units">
            {board.layout.units.map((u) => (
              <section className="bp-unit" key={u.letter} aria-label={`Unit ${u.letter}`}>
                <div className="bp-unit-head">
                  <span className="bp-letter" aria-hidden="true">
                    {u.letter}
                  </span>
                  <span className="bp-unit-name">
                    <b>Unit {u.letter}</b>
                    <span className="bp-meta">
                      {plural(u.shelves.length, 'shelf', 'shelves')}
                      {board.unread ? '' : ` · ${leftOnUnit(u, board.picked)} left on it`}
                    </span>
                  </span>
                </div>
                <div className="bp-cabinet-wrap">
                  <div className="bp-cabinet">
                    {u.shelves.map((row, i) => (
                      <div className="bp-shelf" key={i}>
                        <div className="bp-spots">
                          {row.map((s) => {
                            const l = leftOf(s, board.picked[s.spot] ?? 0, board.unread)
                            return (
                              <div className={`bp-left ${l.kind}`} role="group" aria-label={l.aria} key={s.spot}>
                                <span className="bp-left-top">
                                  <span className="bp-left-code">{s.spot}</span>
                                  {l.tag && <span className="bp-tag">{l.tag}</span>}
                                </span>
                                <span className="bp-left-name">{l.kind === 'empty' ? 'Empty spot' : s.name}</span>
                                {l.kind !== 'empty' && (
                                  <span className="bp-left-count">
                                    <b>{l.big}</b>
                                    <span>{l.unit}</span>
                                  </span>
                                )}
                              </div>
                            )
                          })}
                        </div>
                        <div className="bp-plank" aria-hidden="true" />
                      </div>
                    ))}
                  </div>
                </div>
              </section>
            ))}
          </div>
        </div>
      )}
    </section>
  )
}
