import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { invalidateSales } from '../../lib/invalidate'
import { Link, useParams, useSearchParams } from 'react-router'
import { useAuth } from '../../auth/useAuth'
import { api, apiGet, money, type BuyerSlip, type OrderSlips as Doc, type SlipRow } from '../../lib/api'
import { fmtLongDate, fmtWhen, sheetDate } from '../../lib/format'
import { REFUNDED_LABEL, boxWords, orderStatusLabel } from '../../lib/labels'

const count = (n: number, one: string) => `${n} ${one}${n === 1 ? '' : 's'}`
const slipTitle = (b: Pick<BuyerSlip, 'username' | 'items' | 'gifts'>) =>
  `Username: ${b.username} - ${count(b.items, 'Item')}${b.gifts ? ` + ${count(b.gifts, 'Gift')}` : ''}`
const GIFT_CHOICES = [0, 1, 2, 3, 4, 5]

/**
 * The show's Order Slips, laid out like the sheet staff used to build from Whatnot's shipments
 * tab: a cover with the totals and every buyer A-Z, then one printed page per buyer (most items
 * first) with a row to tick per item and the Ready To Ship / Gift(s) included / Packed by footer.
 */
export function OrderSlips() {
  const { showId = '' } = useParams()
  const [params, setParams] = useSearchParams()
  // `?only=ready`: just the orders that are ready to pick. `?only=pack`: the Orders page's Ready to
  // pack tab ("Print pick list"). `?buyer=`: one buyer's slip, from their row ("Print slip").
  const raw = params.get('only')
  const only = raw === 'ready' || raw === 'pack' ? raw : null
  const buyer = params.get('buyer')?.trim() || null
  const { can } = useAuth()
  const query = new URLSearchParams()
  if (only) query.set('only', only)
  if (buyer) query.set('buyer', buyer)
  const q = useQuery({ queryKey: ['order-slips', showId, only, buyer], queryFn: () => apiGet<Doc>(`/api/orders/shows/${showId}/order-slips${query.size ? '?' + query.toString() : ''}`) })
  const setOnly = (v: 'ready' | 'pack' | null) => {
    const next = new URLSearchParams(params)
    if (v) next.set('only', v)
    else next.delete('only')
    next.delete('buyer')
    setParams(next)
  }
  if (q.isPending) return <p className="muted">Loading…</p>
  if (q.isError) return <p className="form-error">Could not load the order slips.</p>
  const doc = q.data
  const review = doc.slips.filter((b) => b.needsReview).length
  // The server decides what is ready: the order's state alone misses a lot that still needs its product.
  const ready = only === 'ready' && !buyer ? doc.slips.length : (doc.ready ?? doc.slips.filter((b) => b.orderStatus === 'paid').length)
  const everyone = only || buyer ? doc.slips.length + doc.leftOut : doc.slips.length
  return (
    <section className="order-slips">
      <div className="no-print">
        <p>
          <Link to={`/app/orders?view=pack&show=${showId}`}>← Orders</Link>
        </p>
        <div className="page-head">
          <div>
            <h2>
              {buyer ? `Order slip · ${buyer}` : 'Order slips'} · {fmtLongDate(doc.showDate)}
            </h2>
            <div className="sub" data-testid="slips-sub">
              {buyer ? (
                'Just this buyer’s slip: every win and giveaway of the show in one box.'
              ) : only === 'pack' ? (
                <>
                  Everyone in Ready to pack, one slip per buyer.
                  {doc.leftOut > 0 && ` ${count(doc.leftOut, 'other buyer')} of this show ${doc.leftOut === 1 ? 'is' : 'are'} left out: waiting in Need review, or shipped.`}
                </>
              ) : only ? (
                <>
                  Only the orders that are ready to pick: every item paid and named, picking not started.
                  {doc.leftOut > 0 && ` ${count(doc.leftOut, 'other buyer')} of this show ${doc.leftOut === 1 ? 'is' : 'are'} left out: in progress, shipped, waiting in Review, a gift alone, or a slip with a lot that still needs a person.`}
                </>
              ) : (
                'One slip per buyer, ready to print. Cancelled and declined items are left out.'
              )}{' '}
              {can('orders.fulfill') ? 'Set "Gift" on a lot when free gifts go in with it.' : ''}
            </div>
          </div>
          <button className="btn primary" onClick={() => window.print()} disabled={!doc.slips.length}>
            Print order slips
          </button>
        </div>
        <div className="tabs" role="tablist" aria-label="Which buyers">
          <button type="button" role="tab" aria-selected={!only && !buyer} className={only || buyer ? '' : 'active'} onClick={() => setOnly(null)}>
            Everyone
            <span className="tab-count">{everyone}</span>
          </button>
          <button type="button" role="tab" aria-selected={only === 'ready'} className={only === 'ready' ? 'active' : ''} onClick={() => setOnly('ready')}>
            Ready to pick
            <span className="tab-count">{ready}</span>
          </button>
          <button type="button" role="tab" aria-selected={only === 'pack'} className={only === 'pack' ? 'active' : ''} onClick={() => setOnly('pack')} data-testid="slips-pack-tab">
            Ready to pack
            {only === 'pack' && !buyer && <span className="tab-count">{doc.slips.length}</span>}
          </button>
        </div>
        <OrdersRead read={doc.ordersRead ?? null} />
        <WhatnotCheck doc={doc} />
        {review > 0 && (
          <p className="card small" data-testid="slips-review">
            {count(review, 'buyer')} still {review === 1 ? 'has' : 'have'} an item nobody has picked (shown as "No Pick").{' '}
            {can('review.act') ? (
              <>
                <Link to={`/app/review/${showId}`}>Open Review</Link> to name it before printing.
              </>
            ) : (
              'A manager names it in Review: ask one before packing it.'
            )}
          </p>
        )}
      </div>
      {doc.slips.length === 0 ? (
        <div className="empty">
          <b>{buyer ? 'No slip for this buyer' : only === 'pack' ? 'Nothing ready to pack' : only ? 'Nothing ready to pick' : 'No order slips yet'}</b>
          {only ? 'An order is ready as soon as every item in it is paid and named.' : 'Slips appear as soon as this show has a sale.'}
        </div>
      ) : (
        <>
          {!buyer && <Cover doc={doc} />}
          {doc.slips.flatMap((b) =>
            b.boxes.map((box) => (
              <Slip key={`${b.username}:${box.n}`} b={b} box={box} date={sheetDate(doc.showDate)} canEdit={can('orders.fulfill')} />
            )),
          )}
        </>
      )}
    </section>
  )
}

/**
 * Whether the slips hold every order Whatnot has for the show. Read-only, for every role: the
 * people packing cannot open Settings, and a list read before the show ended may be short.
 */
function OrdersRead({ read }: { read: Doc['ordersRead'] }) {
  if (!read) return null
  if (read.live) {
    return (
      <p className="card small" data-testid="orders-read">
        The show is still on air: orders keep arriving{read.at ? ` (last read ${fmtWhen(read.at)})` : ''}. Print the slips again once it has ended.
      </p>
    )
  }
  if (read.final) {
    return (
      <p className="card small muted" data-testid="orders-read">
        Whatnot's orders were read in full after the show ended{read.at ? ` (${fmtWhen(read.at)})` : ''}.
      </p>
    )
  }
  return (
    <div className="card small warn-card" data-testid="orders-read">
      <b>These slips may be missing orders.</b>
      <div>
        Whatnot's orders for this show have not been read since it ended{read.at ? ` (last read ${fmtWhen(read.at)})` : ' (not read yet)'}. This usually sorts itself out within a few minutes; if it does not, tell a manager.
      </div>
    </div>
  )
}

/** Whatnot's Shipments list next to the slips: who Whatnot will ship that the app has no slip
 * for, and the other way round. Screen only; it changes nothing. */
function WhatnotCheck({ doc }: { doc: Doc }) {
  const w = doc.whatnot
  if (!w) {
    return (
      <p className="card small muted" data-testid="whatnot-check">
        {doc.parcelsFromWhatnot
          ? "Whatnot's parcels for this show have not been read yet. Sales Ops reads them from Whatnot by itself once the show has ended; there is nothing to send from the laptop. Until then the slips list what the app recorded."
          : (
              <>
                Whatnot's shipment list has not been read for this show. After the show, open Seller Hub → Shipments on the laptop with Chat Scraper, pick this show, and press <b>Send shipments to Sales Ops</b> in the panel.
              </>
            )}
      </p>
    )
  }
  const read = `${count(w.shipments, 'shipment')} · read ${new Date(w.readAt).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}`
  if (w.lots > 0) {
    const clean = !w.lotsNotInApp && !w.salesNotOnWhatnot
    return (
      <div className={`card small ${clean ? '' : 'warn-card'}`} data-testid="whatnot-check">
        <b>Pick list from Whatnot</b> · {count(w.lots, 'lot')} in {read}
        <div>One row per Whatnot lot. The product is the one in the app, or "No Pick" with what the winner said in chat after the win (their latest word last), for you to pick.</div>
        {clean && <div>Every lot matches a win in the app.</div>}
        {w.lotsNotInApp > 0 && (
          <div data-testid="lots-not-in-app">
            <b>{count(w.lotsNotInApp, 'lot')} on Whatnot with no win in the app</b> (marked "not in app"): check the show's chat for what was picked.
          </div>
        )}
        {w.salesNotOnWhatnot > 0 && (
          <div data-testid="sales-not-on-whatnot">
            <b>{count(w.salesNotOnWhatnot, 'win')} in the app that Whatnot does not list</b> (marked "not on Whatnot"): cancelled there, a misread win, or hidden by Whatnot's status filter. Don't pack them until checked.
          </div>
        )}
      </div>
    )
  }
  const off = doc.slips.filter((b) => b.whatnot && b.whatnot.items !== null && b.whatnot.items !== b.items)
  const clean = !w.missingHere.length && !w.notOnWhatnot.length && !off.length
  return (
    <div className={`card small ${clean ? '' : 'warn-card'}`} data-testid="whatnot-check">
      <b>Whatnot's shipment list</b> · {read}
      {clean && <div>Every buyer and item count matches the slips.</div>}
      {w.missingHere.length > 0 && (
        <div data-testid="missing-here">
          <b>On Whatnot, no slip here:</b> {w.missingHere.join(', ')}. A win the app never recorded: check the show's chat and Review.
        </div>
      )}
      {w.notOnWhatnot.length > 0 && (
        <div data-testid="not-on-whatnot">
          <b>Slip here, not on Whatnot:</b> {w.notOnWhatnot.join(', ')}. Cancelled on Whatnot, or a misread win. (Whatnot's status filter may also hide them.)
        </div>
      )}
      {off.length > 0 && (
        <div data-testid="count-differs">
          <b>Item counts differ:</b> {off.map((b) => `${b.username} (here ${b.items}, Whatnot ${b.whatnot!.items})`).join(', ')}.
        </div>
      )}
    </div>
  )
}

function Cover({ doc }: { doc: Doc }) {
  return (
    <div className="card slip slips-cover" data-testid="slips-cover">
      <h3 className="slips-cover-title">Order Slips</h3>
      <div>Auction Date: {sheetDate(doc.showDate)}</div>
      {doc.only === 'ready' && <div>Ready to pick only</div>}
      {doc.only === 'pack' && <div>Ready to pack only</div>}
      <div className="slips-totals" data-testid="slips-totals">
        <div>Total Buyers: {doc.totals.buyers}</div>
        <div>Total Items: {doc.totals.items}</div>
        <div>Total Gifts: {doc.totals.gifts}</div>
      </div>
      <table className="table slip-table slips-grid">
        <thead>
          <tr>
            <th>Username</th>
            <th>Total Items</th>
            <th>Total Gifts</th>
          </tr>
        </thead>
        <tbody>
          {doc.summary.map((b) => (
            <tr key={b.username}>
              <td>{b.username}</td>
              <td>{b.items}</td>
              <td>{b.gifts}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Slip({ b, box, date, canEdit }: { b: BuyerSlip; box: BuyerSlip['boxes'][number]; date: string; canEdit: boolean }) {
  // A buyer with up to 4 rows has one box and no box words; a bigger one prints a slip per box.
  const split = box.of > 1
  return (
    <div className="card slip slips-page" data-testid={box.n === 1 ? `slip-${b.username}` : `slip-${b.username}-box-${box.n}`}>
      <h3 className="slips-buyer">
        {slipTitle(b)}
        {split && ` · ${boxWords(box.n, box.of)}`}
      </h3>
      {box.n === 1 && (
      <p className="no-print muted small">
        {b.orderId ? <Link to={`/app/orders/${b.orderId}`}>Order #{b.orderId}</Link> : 'Giveaway only'}
        {b.orderStatus && ` · ${orderStatusLabel(b.orderStatus).toLowerCase()}`}
        {b.whatnot && (
          <span data-testid="slip-whatnot">
            {' · Whatnot: '}
            {b.whatnot.items === null ? 'listed' : count(b.whatnot.items, 'item')}
            {b.whatnot.statuses.length ? ` (${b.whatnot.statuses.join(', ')})` : ''}
            {b.whatnot.items !== null && b.whatnot.items !== b.items && <span className="badge warn"> differs</span>}
          </span>
        )}
      </p>
      )}
      <table className="table slip-table slips-grid">
        <thead>
          <tr>
            <th>Auction Date</th>
            <th>Auction Number</th>
            <th>Username</th>
            <th>Product Checklist</th>
            <th>Gift</th>
            <th>Notes</th>
          </tr>
        </thead>
        <tbody>
          {b.rows.slice(box.from, box.to).map((r, i) => (
            <Row key={box.from + i} r={r} date={date} buyer={b.username} canEdit={canEdit} />
          ))}
        </tbody>
      </table>
      <div className="slips-foot">
        <div className="slips-ready">
          <span className="slips-bulb" aria-hidden>💡</span> Ready To Ship <span className="slips-bulb" aria-hidden>💡</span>
        </div>
        <div>☐ Gift(s) included (if applicable)</div>
        <div>Packed by:</div>
        <div className="slips-sign" />
      </div>
    </div>
  )
}

/** The winner's lines, oldest first; with more than fit, the first one, how many were left out, then the last (a changed mind comes last). */
function saidText(r: SlipRow): string {
  const quoted = r.said.map((t) => `“${t}”`)
  if (!r.saidMore) return quoted.join(' · ')
  const [first, ...rest] = quoted
  return [first, `… ${r.saidMore} more …`, ...rest].join(' · ')
}

function Row({ r, date, buyer, canEdit }: { r: SlipRow; date: string; buyer: string; canEdit: boolean }) {
  const qc = useQueryClient()
  const gifts = useMutation({
    mutationFn: (giftCount: number) => api('PATCH', `/api/orders/sales/${r.saleId}/gifts`, { giftCount }),
    // The gift count also shows on the order, the pick list and the buyer's page.
    onSuccess: () => invalidateSales(qc),
  })
  const editable = canEdit && r.kind === 'sale' && r.saleId != null && !r.continued
  const label = r.giftCount ? `Gift ${r.giftCount}` : ''
  const notes = r.priceCents != null ? money(r.priceCents) : r.continued ? '-' : ''
  return (
    <tr className={r.giftCount ? 'has-gift' : undefined} data-testid="slip-row">
      <td>{date}</td>
      <td>
        {r.auction}
        {r.whatnotOrder && !r.continued && <div className="no-print muted small">Order #{r.whatnotOrder}</div>}
        {!r.inApp && <span className="badge warn no-print">not in app</span>}
        {!r.onWhatnot && <span className="badge danger no-print">not on Whatnot</span>}
        {r.refunded && (
          <span className="badge danger" data-testid="slip-refunded">
            {REFUNDED_LABEL}
          </span>
        )}
      </td>
      <td>{buyer}</td>
      <td className={r.matched || r.kind === 'gift' ? undefined : 'unpicked'}>
        {r.product} <span className="tick" />
        {r.said.length > 0 && (
          <div className="slip-said small" data-testid="slip-said">
            Chat: {saidText(r)}
          </div>
        )}
      </td>
      <td className="slip-gift">
        {editable ? (
          <>
            <select
              className="no-print"
              aria-label={`Gifts with ${r.auction}`}
              value={r.giftCount}
              disabled={gifts.isPending}
              onChange={(e) => gifts.mutate(Number(e.target.value))}
            >
              {[...new Set([...GIFT_CHOICES, r.giftCount])].map((n) => (
                <option key={n} value={n}>
                  {n ? `Gift ${n}` : '—'}
                </option>
              ))}
            </select>
            <span className="print-only">{label}</span>
          </>
        ) : (
          label
        )}
        {gifts.isError && <span className="form-error small no-print"> not saved</span>}
      </td>
      <td className="slip-price">{notes}</td>
    </tr>
  )
}
