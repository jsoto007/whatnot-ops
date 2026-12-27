import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'
import { apiGet, type Show, type ShowScore, type WhatnotShowInfo } from '../../lib/api'
import { plural } from '../../lib/format'
import { whatnotShowStatusLabel } from '../../lib/labels'

const fmtDate = (iso: string) => new Date(iso + 'T12:00:00').toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' })
const fmtTime = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })

function ScoreCell({ score }: { score?: ShowScore }) {
  if (!score) return <span className="muted">—</span>
  if (score.percent === null) return <span className="muted small">not over yet</span>
  return (
    <>
      {score.clean && <span className="status paid">Clean</span>} {score.percent}%{score.missed === null && <span className="muted small"> of recorded wins</span>}
    </>
  )
}

export function Shows() {
  const q = useQuery({ queryKey: ['shows'], queryFn: () => apiGet<{ shows: Show[] }>('/api/shows') })
  const wn = useQuery({ queryKey: ['whatnot-shows'], queryFn: () => apiGet<{ connected: boolean; live: WhatnotShowInfo[]; upcoming: WhatnotShowInfo[] }>('/api/whatnot/shows') })
  // Read apart from the list, which never waits for it: the newest shows that sold anything.
  const scores = useQuery({ queryKey: ['show-scores'], queryFn: () => apiGet<{ scores: Record<string, ShowScore> }>('/api/shows/scores') })
  const coming = wn.data?.connected ? [...wn.data.live, ...wn.data.upcoming] : []
  // Shows with no chat and no sales (and not just started) stay out of the way until asked for.
  const [showEmpty, setShowEmpty] = useState(false)
  const all = q.data?.shows ?? []
  const emptyCount = all.filter((s) => s.empty).length
  const listed = showEmpty ? all : all.filter((s) => !s.empty)
  return (
    <section>
      <div className="page-head">
        <div>
          <h2>Shows</h2>
          <div className="sub">Every show the extension has captured, newest first</div>
        </div>
      </div>
      {coming.length > 0 && (
        <div className="card" data-testid="whatnot-coming">
          <h3>On Whatnot</h3>
          <table className="table small">
            <tbody>
              {coming.map((w) => (
                <tr key={w.id}>
                  <td>{w.status === 'scheduled' ? whatnotShowStatusLabel(w.status) : <span className="live-pill">{whatnotShowStatusLabel(w.status)}</span>}</td>
                  <td>{w.title || 'Untitled show'}</td>
                  <td>{w.startsAt ? new Date(w.startsAt).toLocaleString([], { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : 'no time set'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {q.isPending ? (
        <p className="muted">Loading…</p>
      ) : q.isError ? (
        <p className="form-error">Could not load shows.</p>
      ) : all.length === 0 ? (
        <div className="empty">
          <b>No shows yet</b>
          Start the Chat Scraper extension on a live show and it will appear here.
        </div>
      ) : (
        <>
          {emptyCount > 0 && (
            <p className="muted small" data-testid="empty-shows">
              {showEmpty ? `Showing ${plural(emptyCount, 'show', 'shows')} with no chat and no sales.` : `${plural(emptyCount, 'show', 'shows')} with no chat and no sales ${emptyCount === 1 ? 'is' : 'are'} hidden.`}{' '}
              <button type="button" className="btn small ghost" onClick={() => setShowEmpty((v) => !v)} data-testid="empty-shows-toggle">
                {showEmpty ? 'Hide them' : 'Show them'}
              </button>
            </p>
          )}
          <table className="table">
          <thead>
            <tr>
              <th>Show</th>
              <th>Started</th>
              <th>Last update</th>
              <th className="num">Messages</th>
              <th className="num" title="Wins the app read right with nobody correcting them. For the newest shows.">
                Read right
              </th>
            </tr>
          </thead>
          <tbody>
            {listed.map((s) => (
              <tr key={s.id}>
                <td>
                  <Link to={`/app/shows/${s.id}`}>{fmtDate(s.date)}</Link>
                  {s.title && <div className="muted small">{s.title}</div>}
                  {s.recorded === false && <div className="muted small">From Whatnot's orders (not recorded)</div>}
                </td>
                <td>{fmtTime(s.startedAt)}</td>
                <td>{new Date(s.updatedAt).toLocaleString()}</td>
                <td className="num">{s.messageCount}</td>
                <td className="num" data-testid={`score-${s.id}`}>
                  <ScoreCell score={scores.data?.scores?.[s.id]} />
                </td>
              </tr>
            ))}
          </tbody>
          </table>
        </>
      )}
    </section>
  )
}

