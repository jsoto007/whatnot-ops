import { Fragment, useMemo, useState } from 'react'
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router'
import { useAuth } from '../../auth/useAuth'
import { DeleteLaptopData } from '../../components/DeleteLaptopData'
import { MergeShows } from '../../components/MergeShows'
import { LiveGaps } from '../../components/LiveGaps'
import { ShowScoreCard } from '../../components/ShowScoreCard'
import { api, apiGet, money, type ChatMessage, type LiveGap, type ParseStats, type ParsedEvent, type Sale, type SaleChatLine, type SaleProduct, type SaleMode, type SaleStatus, type Show, type ShowSplit, type ShowTiles, type TopBuyer, type TopSku, type WalkAway, type WhatnotRecap as WhatnotRecapData } from '../../lib/api'
import { fmtLongDate, fmtShopClock, fmtShopTime, plural } from '../../lib/format'
import { SALE_MODE_LABEL, lotLabel, otherAccountWords, saleLabel, saleTypeLabel, saleModeHelp, saleModeLabel } from '../../lib/labels'
import { ProductPicker } from '../../components/ProductPicker'
import { ChangeProduct } from '../../components/ChangeProduct'
import { useDebounced } from '../../lib/useDebounced'
import { useShowPulse } from '../../lib/useShowPulse'
import { Kpis, Tally, TopLists } from './Dashboard'
import { Reconcile } from './Reconcile'
import { WhatnotRecap } from './WhatnotNumbers'
import { WhatnotOrders } from './WhatnotOrders'
import { invalidateSales, invalidateShow } from '../../lib/invalidate'
import { picksASpot } from '../../lib/shelves'

const KIND_LABEL: Record<string, string> = { sale: 'Sale', claim: 'Claim', gift: 'Gift', cancel: 'Cancel', payment_failed: 'Payment failed', no_pick: 'No winner', listing: 'Listing', chatter: 'Chatter' }
const TABS = ['sales', 'walkaways', 'payments', 'events', 'messages', 'analytics'] as const
type Tab = (typeof TABS)[number]
const TAB_LABEL: Record<Tab, string> = { sales: 'Sales', walkaways: 'Walked away', payments: 'Payments', events: 'Parsed lines', messages: 'Chat', analytics: 'Analytics' }

/** One show on Whatnot is more than one show here: say so, link the others, offer the merge. */
function SplitWarning({ split, showId, canMerge, onMerge }: { split: ShowSplit; showId: string; canMerge: boolean; onMerge: () => void }) {
  const others = split.shows.filter((x) => String(x) !== showId)
  return (
    <div className="card small warn-card" role="status" data-testid="show-split">
      <b>This show on Whatnot is {plural(split.shows.length, 'show', 'shows')} here</b>, so its sales and a buyer's orders can be split between them.{' '}
      {others.map((x, i) => (
        <Fragment key={x}>
          {i > 0 && ' · '}
          <Link to={`/app/shows/${x}`}>{others.length > 1 ? `Other show ${i + 1}` : 'Open the other show'}</Link>
        </Fragment>
      ))}{' '}
      {canMerge ? (
        <button type="button" className="link" onClick={onMerge} data-testid="show-merge-open">
          Merge into one show…
        </button>
      ) : (
        <span className="muted">The owner can merge them into one.</span>
      )}
    </div>
  )
}

export function ShowDetail() {
  const { id = '' } = useParams()
  const { can, me } = useAuth()
  const qc = useQueryClient()
  const navigate = useNavigate()
  const [deleting, setDeleting] = useState(false)
  const [merging, setMerging] = useState(false)
  const [notice, setNotice] = useState('')
  const [params, setParams] = useSearchParams()
  const asked = (TABS as readonly string[]).includes(params.get('tab') ?? '') ? (params.get('tab') as Tab) : 'sales'
  const setTab = (t: Tab) => {
    const next = new URLSearchParams(params)
    next.set('tab', t)
    setParams(next, { replace: true })
  }
  const show = useQuery({ queryKey: ['show', id], queryFn: () => apiGet<{ show: Show; stats: ParseStats; clockProblems?: ClockProblem[]; otherAccount?: { username: string | null } | null; noShelves?: boolean; laptopNeeded?: boolean; liveGaps?: LiveGap[]; split?: ShowSplit | null }>(`/api/shows/${id}`) })
  const dash = useQuery({ queryKey: ['show-dashboard', id], queryFn: () => apiGet<{ tiles: ShowTiles; topBuyers: TopBuyer[]; topSkus: TopSku[]; winnersWithoutPurchase: WalkAway[]; whatnot?: WhatnotRecapData | null }>(`/api/dashboard/shows/${id}`) })
  const sales = useQuery({ queryKey: ['sales', id], queryFn: () => apiGet<{ sales: Sale[] }>(`/api/shows/${id}/sales`) })
  useShowPulse(id) // a new win or a changed sale refetches the three reads above, no reload
  const parse = useMutation({ mutationFn: () => api<ParseStats>('POST', `/api/shows/${id}/parse`), onSuccess: () => invalidateSales(qc) })
  const aiAudit = useMutation({ mutationFn: () => api<ParseStats>('POST', `/api/shows/${id}/ai-audit`), onSuccess: () => invalidateSales(qc) })

  const t = dash.data?.tiles
  const s = show.data?.show
  const tabs = TABS
  const tab = tabs.includes(asked) ? asked : 'sales'
  const list = sales.data?.sales ?? []
  const walkaways = dash.data?.winnersWithoutPurchase ?? []
  const counts = useMemo(() => countBy(list), [list])
  const started = s ? new Date(s.startedAt) : null
  const updated = s ? new Date(s.updatedAt) : null
  const mins = started && updated ? Math.max(0, Math.round((updated.getTime() - started.getTime()) / 60000)) : 0

  return (
    <section>
      <p>
        <Link to="/app/shows">← Shows</Link>
      </p>
      <div className="page-head show-head">
        <div>
          <h2>
            {s ? fmtLongDate(s.date) : 'Show'} {t?.live && <span className="live-pill">Live</span>}
          </h2>
          {s?.title && (
            <div className="sub" data-testid="show-title">
              {s.title}
              {s.recorded === false ? ' · not recorded on a laptop; its sales come from Whatnot’s orders' : ''}
            </div>
          )}
          {s && (
            <div className="sub">
              Started {fmtShopClock(s.startedAt)} · {t?.live ? `${mins} min so far` : `${mins} min of chat`} · {s.messageCount} messages
              {me?.organization.hostUsername ? ` · host ${me.organization.hostUsername}` : ''}
            </div>
          )}
          {s?.saleMode && <ShowSaleMode show={s} usual={me?.organization.saleMode} canEdit={can('review.act')} />}
          {show.data?.laptopNeeded === false && (
            <div className="sub muted small" data-testid="no-laptop">
              No laptop is needed for this show: the winner, the item and the payment all come from Whatnot's orders.
            </div>
          )}
        </div>
        <span className="row-actions">
          {can('orders.view') && (
            <Link className="btn ghost" to={`/app/orders/slips/${id}`} data-testid="order-slips-link">
              Order slips
            </Link>
          )}
          {can('orders.view') && (
            <Link className="btn ghost" to={`/app/orders/shipping/${id}`} data-testid="show-shipping-link">
              Shipping
            </Link>
          )}
          {can('review.act') && (
            <>
              <button className="btn ghost" onClick={() => parse.mutate()} disabled={parse.isPending} data-testid="parse-now">
                {parse.isPending ? 'Parsing…' : 'Parse now'}
              </button>
              {/* 409 while the worker is parsing this show: "try again in a few seconds" */}
              {parse.isError && (
                <span className="form-error small" data-testid="parse-error">
                  {(parse.error as Error).message}
                </span>
              )}
              <button className="btn ghost" onClick={() => aiAudit.mutate()} disabled={aiAudit.isPending} data-testid="ai-audit" title="Ask the AI supervisor to check this show">
                {aiAudit.isPending ? 'Auditing…' : 'Run AI audit'}
              </button>
              {aiAudit.isError && <span className="form-error small">{(aiAudit.error as Error).message}</span>}
            </>
          )}
          {can('shows.delete') && s && (
            <button className="btn ghost" onClick={() => setDeleting(true)} data-testid="laptop-data-open" title="Delete this show, or what the laptop recorded for it (never Whatnot's own data)">
              Delete show…
            </button>
          )}
        </span>
      </div>
      {deleting && s && (
        <DeleteLaptopData
          showId={id}
          label={`${fmtLongDate(s.date)}${s.title ? ` · ${s.title}` : ''}`}
          onClose={() => setDeleting(false)}
          onDone={(r) => {
            setDeleting(false)
            if (r.showId === null) navigate('/app/shows')
            else setNotice(`Deleted the laptop data: ${plural(r.messages, 'chat line', 'chat lines')} and ${plural(r.sales, 'sale', 'sales')}. What came from Whatnot stays on this show.`)
          }}
        />
      )}
      {merging && s && (
        <MergeShows
          showId={id}
          label={`${fmtLongDate(s.date)}${s.title ? ` · ${s.title}` : ''}`}
          onClose={() => setMerging(false)}
          onDone={(r) => {
            setMerging(false)
            setNotice(`Merged into one show: ${plural(r.sales, 'sale', 'sales')} and ${plural(r.orders, 'order', 'orders')} moved. Nothing changed in stock.`)
            if (String(r.showId) !== id) navigate(`/app/shows/${r.showId}`)
          }}
        />
      )}
      {show.data?.split && !merging && <SplitWarning split={show.data.split} showId={id} canMerge={can('shows.merge')} onMerge={() => setMerging(true)} />}
      {notice && (
        <div className="card small" role="status" data-testid="laptop-data-notice">
          {notice}
        </div>
      )}

      <LiveGaps gaps={show.data?.liveGaps ?? []} />
      {show.data?.otherAccount && (
        <div className="card small warn-card" role="status" data-testid="other-account">
          {otherAccountWords(show.data.otherAccount.username)}
        </div>
      )}
      {!!show.data?.clockProblems?.length && <ClockWarning problems={show.data.clockProblems} />}
      {show.data?.noShelves && (
        <div className="card small warn-card" role="status" data-testid="no-shelves">
          <b>This show has no shelves laid out.</b> Winners pick by typing a shelf spot, so no pick can be read until they are. Every show uses the shop&apos;s shelves.{' '}
          <Link to="/app/shelves">Lay out the shelves</Link>
        </div>
      )}
      {t && <Kpis t={t} label="This show" />}
      {list.length > 0 && <SaleStatusBar counts={counts} />}
      {t && <Tally t={t} />}
      <ShowScoreCard showId={id} />
      {t && s && <NextSteps t={t} counts={counts} walkaways={walkaways.length} showId={id} canReconcile={can('orders.reconcile')} canReview={can('review.act')} onTab={setTab} />}

      <div className="tabs" role="tablist">
        {tabs.map((k) => (
          <button key={k} role="tab" aria-selected={tab === k} className={tab === k ? 'active' : ''} onClick={() => setTab(k)}>
            {TAB_LABEL[k]}
            {k === 'sales' && list.length ? <span className="tab-count">{list.length}</span> : null}
            {k === 'walkaways' && walkaways.length ? <span className="tab-count">{walkaways.length}</span> : null}
          </button>
        ))}
      </div>
      {tab === 'sales' && <SalesTab sales={list} loading={sales.isPending} showId={id} canReview={can('review.act')} />}
      {tab === 'walkaways' && <WalkawaysTab rows={walkaways} loading={dash.isPending} canReview={can('review.act')} showId={id} onTab={setTab} />}
      {tab === 'payments' && (
        <>
          {can('orders.view') && <WhatnotOrders showId={id} canApply={can('orders.reconcile')} />}
          {can('orders.reconcile') ? <Reconcile showId={id} /> : <p className="card muted">Only owners and managers can reconcile payments.</p>}
        </>
      )}
      {tab === 'events' && <EventsTab showId={id} />}
      {tab === 'messages' && <MessagesTab showId={id} />}
      {tab === 'analytics' && dash.data && (
        <>
          {dash.data.whatnot && <WhatnotRecap w={dash.data.whatnot} />}
          <TopLists buyers={dash.data.topBuyers} skus={dash.data.topSkus} />
          {can('reports.view') && can('money.prices') && can('money.totals') && (
            <p>
              <a className="btn" href={`/api/reports/show/${id}.xlsx`}>
                Download this show as .xlsx
              </a>
            </p>
          )}
        </>
      )}
    </section>
  )
}

type Counts = Record<SaleStatus, { n: number; qty: number; cents: number }>
/**
 * How this show sells. It follows the shop's usual way (Settings) until someone chooses
 * otherwise here; every recording of the same Whatnot show gets the same answer.
 */
function ShowSaleMode({ show, usual, canEdit }: { show: Show; usual?: SaleMode; canEdit: boolean }) {
  const qc = useQueryClient()
  const set = useMutation({
    mutationFn: (mode: SaleMode | null) => api<{ show: Show }>('POST', `/api/shows/${show.id}/mode`, { mode }),
    onSuccess: () => invalidateShow(qc),
  })
  const value = show.saleModeSet ? show.saleMode : 'usual'
  return (
    <div className="sub show-mode" data-testid="show-mode">
      {canEdit ? (
        <>
          <label htmlFor="show-mode">Sold as</label>
          <select id="show-mode" className="show-select" value={value} disabled={set.isPending} onChange={(e) => set.mutate(e.target.value === 'usual' ? null : (e.target.value as SaleMode))}>
            <option value="usual">The shop’s usual way{usual ? `: ${saleModeLabel(usual)}` : ''}</option>
            {(Object.keys(SALE_MODE_LABEL) as SaleMode[]).map((m) => (
              <option key={m} value={m}>
                {SALE_MODE_LABEL[m]}
              </option>
            ))}
          </select>
        </>
      ) : (
        <span>
          Sold as: {saleModeLabel(show.saleMode)}
          {show.saleModeSet ? '' : ' (the shop’s usual way)'}
        </span>
      )}
      <span className="muted small">{saleModeHelp(show.saleMode)}</span>
      {set.isError && (
        <span className="form-error small" role="alert">
          {(set.error as Error).message}
        </span>
      )}
    </div>
  )
}

/** A laptop whose clock is out stamps chat a minute from when it was typed. `seconds`: how far ahead it runs (negative: behind), null when it is not one steady figure. */
interface ClockProblem {
  laptop: string | null
  seconds: number | null
}

/**
 * Winners' picks are matched to wins by time. With a laptop whose clock is out, a pick would be
 * handed to the wrong win, so the app suggests none for this show and says what to put right.
 */
function ClockWarning({ problems }: { problems: ClockProblem[] }) {
  return (
    <div className="card small warn-card" role="status" data-testid="clock-warning">
      <b>Winners’ picks are not suggested for this show.</b>
      {problems.map((p, i) => (
        <div key={i}>
          {p.seconds === null
            ? `The clock on ${p.laptop ?? 'a laptop'} was not steady during the show: it was changed, or its uploads came in bursts.`
            : `The clock on ${p.laptop ?? 'a laptop'} is about ${plural(Math.abs(p.seconds), 'second', 'seconds')} ${p.seconds > 0 ? 'fast' : 'slow'}.`}
        </div>
      ))}
      <div className="muted">A pick is matched to its win by time. Set that laptop to set its date and time automatically, then record the next show; the chat itself is all here.</div>
    </div>
  )
}

function countBy(sales: Sale[]): Counts {
  const c = {} as Counts
  for (const s of sales) {
    const e = (c[s.status] ??= { n: 0, qty: 0, cents: 0 })
    e.n += 1
    e.qty += s.quantity
    // A price the server left out (money.prices) makes the sum unknown: shown as a dash.
    e.cents += s.priceCents === undefined ? NaN : (s.priceCents ?? 0) * s.quantity
  }
  return c
}

const ORDER: SaleStatus[] = ['fulfilled', 'paid', 'reserved', 'detected', 'payment_failed', 'cancelled']
const LABEL: Record<SaleStatus, string> = { fulfilled: 'Shipped', paid: 'Paid', reserved: 'Reserved', detected: 'Needs a decision', payment_failed: 'Payment declined', cancelled: 'Cancelled' }

/** Where every sale of the show stands, as one bar: the reader sees at once how much money is settled. */
function SaleStatusBar({ counts }: { counts: Counts }) {
  const total = ORDER.reduce((n, k) => n + (counts[k]?.n ?? 0), 0) || 1
  return (
    <div className="card statusbar" data-testid="status-bar">
      <div className="statusbar-track" aria-hidden>
        {ORDER.map((k) => (counts[k]?.n ? <span key={k} className={`seg ${k}`} style={{ width: `${(100 * counts[k].n) / total}%` }} title={`${LABEL[k]}: ${counts[k].n}`} /> : null))}
      </div>
      <ul className="statusbar-legend">
        {ORDER.map((k) =>
          counts[k]?.n ? (
            <li key={k}>
              <span className={`dot ${k}`} /> <b>{counts[k].n}</b> {LABEL[k].toLowerCase()} <span className="muted">· {money(counts[k].cents)}</span>
            </li>
          ) : null,
        )}
      </ul>
    </div>
  )
}

function NextSteps({ t, counts, walkaways, showId, canReconcile, canReview, onTab }: { t: ShowTiles; counts: Counts; walkaways: number; showId: string; canReconcile: boolean; canReview: boolean; onTab: (t: Tab) => void }) {
  const steps: React.ReactNode[] = []
  if (walkaways) steps.push(<li key="w">{walkaways} winner{walkaways === 1 ? '' : 's'} walked away (nothing picked, cancelled, unpaid) — <a href="#walkaways" onClick={(e) => { e.preventDefault(); onTab('walkaways') }}>see who</a></li>)
  if (canReview && t.openReviews) steps.push(<li key="r">{t.openReviews} line{t.openReviews === 1 ? '' : 's'} need{t.openReviews === 1 ? 's' : ''} a decision — <Link to={`/app/review/${showId}`}>open Review</Link></li>)
  // Whatnot charges every win, so sales are paid at once. Only sales recorded before that (still
  // reserved) wait for the payment file.
  const open = counts.reserved?.n ?? 0
  if (canReconcile && open && !t.live) steps.push(<li key="p">{open} older sale{open === 1 ? '' : 's'} still wait{open === 1 ? 's' : ''} for the payment file — <a href="#payments" onClick={(e) => { e.preventDefault(); onTab('payments') }}>reconcile payments</a></li>)
  if (t.toFulfil) steps.push(<li key="f">{t.toFulfil} paid order{t.toFulfil === 1 ? '' : 's'} ready to pick — <Link to={`/app/orders?view=pack&show=${showId}`}>open Ready to pack</Link></li>)
  if (!steps.length) return null
  return (
    <div className="card next-steps" data-testid="next-steps">
      <b>Next</b>
      <ul>{steps}</ul>
    </div>
  )
}

const FILTERS: { key: string; label: string; match: (s: Sale) => boolean }[] = [
  { key: 'all', label: 'All', match: () => true },
  { key: 'paid', label: 'Paid', match: (s) => s.status === 'paid' || s.status === 'fulfilled' },
  // A win settled with no product (not one of ours, or it already left) is decided.
  { key: 'flagged', label: 'Needs a decision', match: (s) => (s.flagged || s.status === 'detected') && !s.notOurs },
  // A decline whose win was paid on a retry is history, not a declined or lost win.
  { key: 'declined', label: 'Payment declined', match: (s) => s.status === 'payment_failed' && !s.paidOnRetry },
  { key: 'lost', label: 'Cancelled / declined', match: (s) => s.status === 'cancelled' || (s.status === 'payment_failed' && !s.paidOnRetry) },
]

/**
 * Whether a person can name this sale's product right here, beside its chat: a win still
 * waiting for its product whose open question in Review is "which product is it?".
 * `canReview`: the person may settle Review questions (`review.act`).
 */
function canName(s: Sale, canReview: boolean): boolean {
  return canReview && s.status === 'detected' && s.review?.reason === 'unmatched_item'
}

/**
 * Whether a person can change this sale's product from here: the same rule as the Orders page
 * (`Actions`, `OrderProducts`): `review.act`, a sale that stands with a product (paid or
 * reserved), and its buyer's order neither shipped nor cancelled. A win with no product is
 * named through the picker beside it instead.
 */
function canChange(s: Sale, canReview: boolean): boolean {
  return canReview && !!s.sku && (s.status === 'paid' || s.status === 'reserved') && s.orderStatus !== 'shipped' && s.orderStatus !== 'cancelled'
}

/** A change to one sale's products: change one (which, when it holds several), or add one. */
interface ProductChange {
  sale: Sale
  product?: SaleProduct
  add?: boolean
}

/**
 * Sales grouped by buyer, the way the team's sheet reads, with the line number so a row can
 * be found in chat. Each sale can open what its winner said around the win, to hold a
 * "can I get the blue one instead" against the item and price recorded. A win still waiting
 * for its product is named from here, with that chat in the same dialog.
 */
function SalesTab({ sales, loading, showId, canReview }: { sales: Sale[]; loading: boolean; showId: string; canReview: boolean }) {
  const qc = useQueryClient()
  const [filter, setFilter] = useState('all')
  const [q, setQ] = useState('')
  const [open, setOpen] = useState<Set<number>>(() => new Set())
  const [picking, setPicking] = useState<Sale | null>(null)
  const [changing, setChanging] = useState<ProductChange | null>(null)
  const [toast, setToast] = useState('')
  /** The dialog stays up until the list has refetched, so no button can act on a lot just settled. */
  const named = async (msg: string) => {
    await invalidateSales(qc)
    setPicking(null)
    setChanging(null)
    setToast(msg)
  }
  const toggle = (id: number) =>
    setOpen((cur) => {
      const next = new Set(cur)
      if (!next.delete(id)) next.add(id)
      return next
    })
  const f = FILTERS.find((x) => x.key === filter)!
  const visible = useMemo(() => {
    const needle = q.toLowerCase()
    return sales.filter((s) => f.match(s) && (!q || s.buyer.toLowerCase().includes(needle) || s.item.toLowerCase().includes(needle)))
  }, [sales, f, q])
  const groups = useMemo(() => {
    const m = new Map<string, Sale[]>()
    for (const s of visible) (m.get(s.buyer) ?? m.set(s.buyer, []).get(s.buyer)!).push(s)
    return [...m.entries()].sort((a, b) => (a[1][0]!.seq ?? 0) - (b[1][0]!.seq ?? 0))
  }, [visible])
  if (loading) return <p className="muted">Loading…</p>
  if (!sales.length)
    return (
      <div className="empty">
        <b>No sales detected yet</b>
        Sales appear as the chat is parsed; press "Parse now" if the show has chat but nothing here.
      </div>
    )
  return (
    <>
      {toast && (
        <div className="card small" role="status" data-testid="product-named">
          {toast}
        </div>
      )}
      <div className="toolbar">
        <div className="chips filter" role="group" aria-label="Filter sales">
          {FILTERS.map((x) => {
            const n = sales.filter(x.match).length
            return (
              <button key={x.key} className={'chip' + (filter === x.key ? ' on' : '')} onClick={() => setFilter(x.key)} disabled={!n && x.key !== 'all'}>
                {x.label} <span className="chip-n">{n}</span>
              </button>
            )
          })}
        </div>
        <input type="search" placeholder="Buyer or item" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search sales" />
      </div>
      <table className="table sales-by-buyer" data-testid="sales">
        <thead>
          <tr>
            <th>Buyer</th>
            <th>#</th>
            <th title="Central time">Won</th>
            <th>Item</th>
            <th className="num">Qty</th>
            <th className="num">Total</th>
            <th>Type</th>
            <th>Status</th>
            <th>Chat</th>
          </tr>
        </thead>
        <tbody>
          {groups.map(([buyer, rows]) =>
            rows.map((s, i) => (
              <Fragment key={s.id}>
              <tr className={(s.flagged ? 'low ' : '') + (i === 0 ? 'group-start' : '')} data-testid={`sale-${s.id}`}>
                <td>{i === 0 ? <b>{buyer}</b> : <span className="muted small">↳</span>}</td>
                <td className="num muted">{s.seq ?? ''}</td>
                <td className="muted small nowrap" data-testid={`won-at-${s.id}`}>{s.wonAt ? fmtShopTime(s.wonAt) : '—'}</td>
                <td title={s.rawText ?? ''}>
                  {s.sku ? `${s.sku.productName} ${s.sku.name}`.trim() : s.item}
                  {s.sku ? <code className="sku">{s.sku.code}</code> : <span className="badge warn">unmatched</span>}
                  {/* A named win still says which listing it was won on. */}
                  {s.sku && s.item && s.item.toLowerCase() !== `${s.sku.productName} ${s.sku.name}`.trim().toLowerCase() && (
                    <div className="muted small" data-testid={`won-auction-${s.id}`}>
                      {s.saleType === 'buy_it_now' ? 'Bought' : 'Won'}: {s.item}
                    </div>
                  )}
                  {canChange(s, canReview) && (
                    <div className="row-actions">
                      {/* One product: change it. Several ("two for one"): change each by name, as Orders does. */}
                      {((s.products ?? []).length > 1 ? s.products! : [undefined]).map((p) => (
                        <button key={p?.rowId ?? 0} type="button" className="btn ghost small" onClick={() => setChanging({ sale: s, product: p })} data-testid={`change-product-${s.id}`}>
                          {p ? `Change ${p.sku.productName}` : 'Change product'}
                        </button>
                      ))}
                      <button type="button" className="btn ghost small" onClick={() => setChanging({ sale: s, add: true })} data-testid={`add-product-${s.id}`}>
                        Add a product
                      </button>
                    </div>
                  )}
                </td>
                <td className="num">{s.quantity}</td>
                <td className="num">{money(s.priceCents === undefined ? undefined : (s.priceCents ?? 0) * s.quantity)}</td>
                <td className="muted">{saleTypeLabel(s.saleType) || lotLabel(s.auctionType)}</td>
                <td>
                  {canName(s, canReview) ? (
                    <button type="button" className={`status ${s.status} status-btn`} onClick={() => setPicking(s)} data-testid={`name-product-${s.id}`} title="Choose the product, with what the winner said beside it">
                      {saleLabel(s)} · choose product
                    </button>
                  ) : canReview && s.status === 'detected' && s.review && !s.notOurs ? (
                    // Another kind of question (a declined card, a lot won twice): settled in Review.
                    <Link to={`/app/review/${showId}`} className={`status ${s.status} status-btn`} data-testid={`open-review-${s.id}`} title="Open this show's Review">
                      {saleLabel(s)}
                    </Link>
                  ) : (
                    <span className={`status ${s.paidOnRetry ? 'retried' : s.status}`}>{saleLabel(s)}</span>
                  )}
                  {s.statusReason && <div className="muted small">{s.statusReason}</div>}
                </td>
                <td>
                  {s.chat?.length ? (
                    <button className="btn ghost small" aria-expanded={open.has(s.id)} onClick={() => toggle(s.id)} data-testid={`chat-toggle-${s.id}`} title="What the winner said around this win">
                      {s.chat.length} line{s.chat.length === 1 ? '' : 's'}
                    </button>
                  ) : (
                    <span className="muted small">—</span>
                  )}
                </td>
              </tr>
              {open.has(s.id) && s.chat && (
                <tr className="sale-chat-row">
                  <td colSpan={10}>
                    <SaleChat sale={s} lines={s.chat} onName={canName(s, canReview) ? () => setPicking(s) : undefined} />
                  </td>
                </tr>
              )}
              </Fragment>
            )),
          )}
        </tbody>
      </table>
      {changing && <ChangeProduct sale={changing.sale} buyer={changing.sale.buyer} showDate={changing.sale.showDate} product={changing.product} add={changing.add} onClose={() => setChanging(null)} onDone={named} />}
      {picking?.review && (
        <ProductPicker
          // One win at a time: here the person is reading this winner's own chat, so the
          // "also use it for the other lots" box is not offered (Orders and Review offer it).
          target={{ sale: picking, buyer: picking.buyer, showDate: picking.showDate, reviewId: picking.review.id, similar: [] }}
          context={<WinnerSaid sale={picking} />}
          giftFor={{ saleId: picking.id }}
          onClose={() => setPicking(null)}
          onDone={named}
        />
      )}
    </>
  )
}

const ROLE_LABEL: Record<SaleChatLine['role'], string> = { buyer: 'winner', host: 'host', platform: 'platform', other: 'mentions' }

function ChatLines({ lines }: { lines: SaleChatLine[] }) {
  return (
    <div className="chat small">
      {lines.map((c) => (
        <div className={'chat-line' + (c.role === 'buyer' ? ' hit' : '') + (c.role !== 'host' && c.role !== 'platform' && picksASpot(c.body) ? ' picked' : '')} key={`${c.capturedAt}-${c.seq}`}>
          <span className="t">{fmtShopTime(c.capturedAt)}</span>
          <span className="u">
            {c.username || 'platform'} <span className="muted small">· {ROLE_LABEL[c.role]}</span>
          </span>
          <span>{c.body}</span>
        </div>
      ))}
    </div>
  )
}

/** The winner's lines next to what was recorded: the person decides if the item or price should change. */
function SaleChat({ sale, lines, onName }: { sale: Sale; lines: SaleChatLine[]; onName?: () => void }) {
  return (
    <div className="sale-chat" data-testid={`sale-chat-${sale.id}`}>
      <p className="muted small">
        Recorded: <b>{sale.sku ? `${sale.sku.productName} ${sale.sku.name}`.trim() : sale.item || 'no item named'}</b> at <b>{money(sale.priceCents)}</b>
        {sale.wonAt ? ` · won ${fmtShopTime(sale.wonAt)}` : ''}. Chat is shown as typed.
        {onName && (
          <>
            {' '}
            <button type="button" className="btn small primary" onClick={onName} data-testid={`name-from-chat-${sale.id}`}>
              Choose the product
            </button>
          </>
        )}
      </p>
      <ChatLines lines={lines} />
    </div>
  )
}

/** Inside the product dialog: what the winner said around the win, to choose from. */
function WinnerSaid({ sale }: { sale: Sale }) {
  return (
    <div className="sale-chat picker-chat" data-testid={`picker-chat-${sale.id}`}>
      <p className="muted small">
        Chat around <b>{sale.buyer}</b>’s win{sale.wonAt ? ` (${fmtShopTime(sale.wonAt)})` : ''}, as typed:
      </p>
      {sale.chat?.length ? <ChatLines lines={sale.chat} /> : <p className="muted small">No chat from around this win was recorded.</p>}
    </div>
  )
}

const WALKAWAY_CLASS: Record<WalkAway['outcome'], string> = { no_item: 'detected', cancelled: 'cancelled', payment_failed: 'payment_failed', unpaid: 'reserved', unconfirmed: 'detected' }

/** Winners with nothing to pack: who won, why nothing is going out, and the chat line to check. */
function WalkawaysTab({ rows, loading, canReview, showId, onTab }: { rows: WalkAway[]; loading: boolean; canReview: boolean; showId: string; onTab: (t: Tab) => void }) {
  if (loading) return <p className="muted">Loading…</p>
  if (!rows.length)
    return (
      <div className="empty" data-testid="walkaways-empty">
        <b>Every winner has something to pack</b>
        Buyers who won and picked nothing, cancelled, failed to pay or are missing from the payment file will show here.
      </div>
    )
  const unconfirmed = rows.filter((r) => r.outcome === 'unconfirmed').length
  return (
    <>
      <p className="muted small">
        One row per win that ended with nothing to pack. "Won, nothing picked" is the sheet's No-Pick; the line number finds the moment in <a href="#messages" onClick={(e) => { e.preventDefault(); onTab('messages') }}>Chat</a>.
        {unconfirmed > 0 && canReview && (
          <>
            {' '}
            {unconfirmed} win{unconfirmed === 1 ? ' is' : 's are'} waiting for a decision in <Link to={`/app/review/${showId}`}>Review</Link>.
          </>
        )}
      </p>
      <table className="table walkaways" data-testid="walkaways">
        <thead>
          <tr>
            <th>Buyer</th>
            <th>Outcome</th>
            <th>Item</th>
            <th className="num">Qty</th>
            <th className="num">#</th>
            <th>Note</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={`${r.outcome}-${r.saleId ?? r.seq ?? i}`} data-testid={`walkaway-${r.buyer}`}>
              <td>
                <b>{r.buyer}</b>
              </td>
              <td>
                <span className={`status ${WALKAWAY_CLASS[r.outcome]}`}>{r.label}</span>
              </td>
              <td>{r.item || <span className="muted">nothing named</span>}</td>
              <td className="num">{r.quantity}</td>
              <td className="num muted">{r.seq ?? ''}</td>
              <td className="muted small">{r.note}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  )
}

function EventsTab({ showId }: { showId: string }) {
  const [kind, setKind] = useState('')
  const q = useQuery({ queryKey: ['events', showId, kind], queryFn: () => apiGet<{ events: ParsedEvent[]; total: number }>(`/api/shows/${showId}/events?limit=500&kind=${kind}`) })
  return (
    <>
      <p className="muted small">Every chat line the rules understood, with the rule that fired. Chatter is hidden unless you pick it.</p>
      <div className="toolbar">
        <select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Event kind">
          <option value="">All but chatter</option>
          {Object.keys(KIND_LABEL).map((k) => (
            <option key={k} value={k}>
              {KIND_LABEL[k]}
            </option>
          ))}
        </select>
        <span className="muted">{q.data ? `${q.data.total} lines` : ''}</span>
      </div>
      {q.data && (
        <table className="table small">
          <thead>
            <tr>
              <th>#</th>
              <th>Kind</th>
              <th>Buyer</th>
              <th>Item</th>
              <th className="num">Qty</th>
              <th>Price</th>
              <th>Confidence</th>
              <th>Line</th>
            </tr>
          </thead>
          <tbody>
            {q.data.events.map((e) => (
              <tr key={e.id}>
                <td className="num">{e.seq}</td>
                <td>
                  <span className={'status ' + (e.kind === 'sale' ? 'paid' : e.kind === 'cancel' || e.kind === 'payment_failed' ? 'cancelled' : '')}>{KIND_LABEL[e.kind]}</span>
                </td>
                <td>{e.buyer}</td>
                <td>{e.item}</td>
                <td className="num">{e.quantity}</td>
                <td>{money(e.priceCents)}</td>
                <td className="muted num">{Math.round(e.confidence * 100)}%</td>
                <td className="muted">{e.rawText}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  )
}

/** How long the search box waits for typing to pause before it asks the server. */
export const CHAT_SEARCH_MS = 300

/** Lines asked for at a time; the server gives at most 1000. */
export const CHAT_PAGE = 500

type MessagePage = { total: number; messages: ChatMessage[] }

function MessagesTab({ showId }: { showId: string }) {
  const [q, setQ] = useState('')
  // One request per pause in typing, not per keystroke (each is a search of the whole show and
  // counts against the chat-search rate limit); the last results stay up meanwhile.
  const term = useDebounced(q, CHAT_SEARCH_MS)
  // Every line of the show, a page at a time: a long show has thousands, and the newest are at
  // the end (a list cut at the first page hid them).
  const pages = useInfiniteQuery({
    queryKey: ['messages', showId, term],
    queryFn: ({ pageParam }) => apiGet<MessagePage>(`/api/shows/${showId}/messages?limit=${CHAT_PAGE}&offset=${pageParam}&q=${encodeURIComponent(term)}`),
    initialPageParam: 0,
    getNextPageParam: (last, all) => {
      const loaded = all.reduce((n, p) => n + p.messages.length, 0)
      return last.messages.length > 0 && loaded < last.total ? loaded : undefined
    },
    // Keep the last results while a new search loads, but never another show's lines.
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[1] === showId ? keepPreviousData(prev) : undefined),
  })
  const msgs = useMemo(() => {
    const all = pages.data?.pages
    if (!all?.length) return undefined
    // A line that arrived while paging can shift a page by one: each line is shown once.
    const seen = new Set<number>()
    const messages = all.flatMap((p) => p.messages).filter((m) => !seen.has(m.id) && (seen.add(m.id), true))
    return { total: all[all.length - 1]!.total, messages }
  }, [pages.data])
  const left = msgs ? Math.max(0, msgs.total - msgs.messages.length) : 0
  // The lines where a winner picked a product: read once per visit, not per page or search.
  const picks = useQuery({
    queryKey: ['message-picks', showId],
    queryFn: () => apiGet<{ messageIds: number[] }>(`/api/shows/${showId}/messages/picks`),
  })
  // The server's picks (a spot laid out with a product), and any viewer's line naming one spot
  // ("I pick A24"): both in light green.
  const picked = useMemo(() => {
    const ids = new Set(picks.data?.messageIds ?? [])
    for (const m of msgs?.messages ?? []) if (m.username && picksASpot(m.body)) ids.add(m.id)
    return ids
  }, [picks.data, msgs])
  return (
    <>
      <div className="toolbar">
        <input type="search" placeholder="Buyer name or word" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search messages" />
        <span className="muted">{msgs ? `${msgs.total} message${msgs.total === 1 ? '' : 's'}` : ''}</span>
        {picked.size > 0 && (
          <span className="muted small" data-testid="picked-key">
            <span className="picked-swatch" aria-hidden="true" /> a buyer picked a shelf spot
          </span>
        )}
      </div>
      {msgs && (
        <div className="chat">
          {msgs.messages.map((m) => (
            <div className={'chat-line' + (picked.has(m.id) ? ' picked' : '')} key={m.id} data-testid={picked.has(m.id) ? `picked-${m.id}` : undefined} title={picked.has(m.id) ? 'A buyer picked a shelf spot here' : undefined}>
              <span className="t">{fmtShopClock(m.capturedAt)}</span>
              <span className="u">{m.username || <span className="muted">platform</span>}</span>
              <span>{m.body}</span>
            </div>
          ))}
        </div>
      )}
      {pages.hasNextPage && (
        <p className="muted small" data-testid="messages-more">
          Showing {msgs?.messages.length ?? 0} of {msgs?.total ?? 0}.{' '}
          <button type="button" className="btn small" onClick={() => void pages.fetchNextPage()} disabled={pages.isFetchingNextPage} data-testid="messages-more-button">
            {pages.isFetchingNextPage ? 'Loading…' : `Show the next ${Math.min(CHAT_PAGE, left)}`}
          </button>
        </p>
      )}
    </>
  )
}
