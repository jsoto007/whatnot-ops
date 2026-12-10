import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router'
import { AuthContext, type AuthState } from '../../auth/context'
import type { OrderSlips as Doc, SlipRow } from '../../lib/api'
import { OrderSlips } from './OrderSlips'

const auth = (permissions: string[]): AuthState => ({
  me: {
    user: { id: 1, email: 'f@x.test', name: 'Fran', role: 'fulfillment', disabled: false, createdAt: '', lastLoginAt: null },
    organization: { id: 1, name: 'Demo Card Shop', slug: 'demo', hostUsername: 'host_shop' },
    permissions,
  },
  loading: false,
  signupsOpen: false,
  signupAdminOnly: false,
  setupCodeRequired: false,
  can: (p) => permissions.includes(p),
  setMe: () => {},
  logout: async () => {},
})

const row = (over: Partial<SlipRow>): SlipRow => ({
  kind: 'sale',
  saleId: 1,
  auction: 'Quick Hit 2',
  product: '4 In 1 Video Making Kit',
  matched: true,
  giftCount: 0,
  priceCents: 1489,
  continued: false,
  whatnotOrder: null,
  inApp: true,
  onWhatnot: true,
  said: [],
  saidMore: 0,
  ...over,
})

/** The server's boxes for `n` rows: chunks of 4 (`order_slips.slip_boxes`). */
const boxesOf = (n: number) => {
  const of = Math.max(1, Math.ceil(n / 4))
  return Array.from({ length: of }, (_, i) => ({ n: i + 1, of, from: i * 4, to: Math.min(n, i * 4 + 4) }))
}

const doc: Doc = {
  showId: 3,
  showDate: '2026-10-31',
  only: null,
  leftOut: 0,
  totals: { buyers: 2, items: 4, gifts: 2 },
  summary: [
    { username: 'Jessica88aguirre', items: 3, gifts: 2 },
    { username: 'Tinalou13699', items: 1, gifts: 0 },
  ],
  slips: [
    {
      username: 'Jessica88aguirre',
      orderId: 7,
      orderStatus: 'open',
      needsReview: true,
      items: 3,
      gifts: 2,
      rows: [
        row({ saleId: 1, giftCount: 2, priceCents: 3644, auction: 'Quick Hit 127', product: 'Electric Neck Fan With Mist' }),
        row({ saleId: 2, auction: 'Ultra 20', product: 'No Pick', matched: false, priceCents: 3765 }),
        row({ saleId: 2, auction: 'Ultra 20', product: 'No Pick', matched: false, priceCents: null, continued: true }),
      ],
      boxes: boxesOf(3),
      whatnot: null,
    },
    {
      username: 'Tinalou13699',
      orderId: 8,
      orderStatus: 'paid',
      needsReview: false,
      items: 1,
      gifts: 0,
      rows: [row({ saleId: 3, auction: 'Quick Hit 1', priceCents: 1670 })],
      boxes: boxesOf(1),
      whatnot: null,
    },
  ],
  whatnot: null,
}

function mount(permissions: string[], d: Doc = doc, path = '/app/orders/slips/3') {
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.includes('/order-slips')) return new Response(JSON.stringify(d), { status: 200 })
    if (url.endsWith('/api/auth/csrf')) return new Response(JSON.stringify({ token: 't' }), { status: 200 })
    if (init?.method === 'PATCH') return new Response(JSON.stringify({ saleId: 3, giftCount: 1 }), { status: 200 })
    return new Response('{}', { status: 404 })
  })
  vi.stubGlobal('fetch', fetch)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={auth(permissions)}>
        <MemoryRouter initialEntries={[path]}>
          <Routes>
            <Route path="/app/orders/slips/:showId" element={<OrderSlips />} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  return fetch
}

test('a refunded win is marked Refunded on the slip, which prints', async () => {
  const refunded: Doc = {
    ...doc,
    slips: [{ ...doc.slips[1]!, refunded: true, rows: [row({ saleId: 3, refunded: true })] }, doc.slips[0]!],
  }
  mount(['orders.view'], refunded)
  const badge = await screen.findByTestId('slip-refunded')
  expect(badge).toHaveTextContent('Refunded')
  expect(badge.className).not.toContain('no-print')
  expect(screen.getAllByTestId('slip-refunded')).toHaveLength(1)
})

test('the cover and each buyer slip read like the shop sheet', async () => {
  mount(['orders.view'])
  const cover = await screen.findByTestId('slips-cover')
  expect(cover).toHaveTextContent('Auction Date: 10-31-2026')
  expect(cover).not.toHaveTextContent('Ready to pick only')
  expect(screen.getByRole('tab', { name: /Everyone/ })).toHaveAttribute('aria-selected', 'true')
  expect(screen.getByRole('tab', { name: /Ready to pick/ })).toHaveTextContent('1') // Tinalou13699's order is paid
  expect(screen.getByRole('link', { name: '← Orders' })).toHaveAttribute('href', '/app/orders?view=pack&show=3')
  expect(screen.getByTestId('slips-totals')).toHaveTextContent('Total Buyers: 2Total Items: 4Total Gifts: 2')

  const jess = screen.getByTestId('slip-Jessica88aguirre')
  expect(within(jess).getByRole('heading')).toHaveTextContent('Username: Jessica88aguirre - 3 Items + 2 Gifts')
  const rows = within(jess).getAllByTestId('slip-row')
  expect(rows[0]).toHaveTextContent('10-31-2026Quick Hit 127Jessica88aguirreElectric Neck Fan With Mist Gift 2$36.44')
  expect(rows[0]).toHaveClass('has-gift')
  expect(rows[1]).toHaveTextContent('$37.65')
  expect(rows[2]!.lastElementChild).toHaveTextContent(/^-$/) // the lot's second pick: price is on the row above
  expect(within(jess).getByText('Ready To Ship', { exact: false })).toBeInTheDocument()
  expect(screen.getByTestId('slip-Tinalou13699')).toHaveTextContent('Username: Tinalou13699 - 1 Item')
  expect(screen.getByTestId('slips-review')).toHaveTextContent('1 buyer still has an item nobody has picked')
  // a viewer sees the gift count but cannot change it
  expect(screen.queryByRole('combobox')).toBeNull()
})

test('fulfilment sets how many gifts go in with a lot', async () => {
  const fetch = mount(['orders.view', 'orders.fulfill'])
  const tina = await screen.findByTestId('slip-Tinalou13699')
  fireEvent.change(within(tina).getByRole('combobox', { name: 'Gifts with Quick Hit 1' }), { target: { value: '1' } })
  await waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/orders/sales/3/gifts', expect.objectContaining({ method: 'PATCH', body: JSON.stringify({ giftCount: 1 }) })))
  // the continued row of a two-pick lot has no control of its own
  expect(within(screen.getByTestId('slip-Jessica88aguirre')).getAllByRole('combobox')).toHaveLength(2)
})

test("Whatnot's shipment list is checked against the slips, on screen only", async () => {
  mount(['orders.view'])
  const check = await screen.findByTestId('whatnot-check')
  expect(check).toHaveTextContent('has not been read for this show')
  expect(check).toHaveTextContent('Send shipments to Sales Ops') // not connected: the laptop sends them
})

test('a shop connected to Whatnot is not sent to the laptop: the app reads the parcels itself', async () => {
  mount(['orders.view'], { ...doc, parcelsFromWhatnot: true })
  const check = await screen.findByTestId('whatnot-check')
  expect(check).toHaveTextContent('Sales Ops reads them from Whatnot by itself once the show has ended')
  expect(check).not.toHaveTextContent('Send shipments')
  expect(check).not.toHaveTextContent('Chat Scraper')
})

test('differences with Whatnot are spelled out', async () => {
  const [jess, tina] = doc.slips
  mount(['orders.view'], {
    ...doc,
    slips: [{ ...jess!, whatnot: { items: 4, statuses: ['Unfulfilled'] } }, { ...tina!, whatnot: { items: 1, statuses: ['Shipped'] } }],
    whatnot: { readAt: '2026-11-01T02:00:00Z', shipments: 3, lots: 0, lotsNotInApp: 0, salesNotOnWhatnot: 0, missingHere: ['nolan_k'], notOnWhatnot: [] },
  })
  const check = await screen.findByTestId('whatnot-check')
  expect(check.closest('.no-print')).not.toBeNull() // never printed
  expect(within(check).getByTestId('missing-here')).toHaveTextContent('nolan_k')
  expect(within(check).getByTestId('count-differs')).toHaveTextContent('Jessica88aguirre (here 3, Whatnot 4)')
  expect(within(screen.getByTestId('slip-Jessica88aguirre')).getByTestId('slip-whatnot')).toHaveTextContent('Whatnot: 4 items (Unfulfilled) differs')
  expect(within(screen.getByTestId('slip-Tinalou13699')).getByTestId('slip-whatnot')).toHaveTextContent('Whatnot: 1 item (Shipped)')
})

test("with Whatnot's lots read, each row shows its order number, its flags and what the winner said", async () => {
  const [jess] = doc.slips
  mount(['orders.view'], {
    ...doc,
    slips: [
      {
        ...jess!,
        rows: [
          row({ saleId: 1, auction: 'Listing 73', product: 'No Pick', matched: false, priceCents: 1700, whatnotOrder: '1462657228', said: ['can I get the Fitness Ball'] }),
          row({ saleId: null, auction: 'Listing 79', product: 'No Pick', matched: false, priceCents: 1500, whatnotOrder: '1462660717', inApp: false }),
          row({ saleId: 2, auction: 'Quick Hit 3', priceCents: 800, onWhatnot: false }),
        ],
      },
    ],
    whatnot: { readAt: '2026-11-01T02:00:00Z', shipments: 2, lots: 2, lotsNotInApp: 1, salesNotOnWhatnot: 1, missingHere: [], notOnWhatnot: [] },
  })
  const check = await screen.findByTestId('whatnot-check')
  expect(check).toHaveTextContent('Pick list from Whatnot · 2 lots in 2 shipments')
  expect(within(check).getByTestId('lots-not-in-app')).toHaveTextContent('1 lot on Whatnot with no win in the app')
  expect(within(check).getByTestId('sales-not-on-whatnot')).toHaveTextContent('1 win in the app that Whatnot does not list')
  const [first, second, third] = within(screen.getByTestId('slip-Jessica88aguirre')).getAllByTestId('slip-row')
  expect(first).toHaveTextContent('Order #1462657228')
  expect(within(first!).getByTestId('slip-said')).toHaveTextContent('Chat: “can I get the Fitness Ball”')
  expect(second).toHaveTextContent('not in app')
  expect(within(second!).queryByRole('combobox')).toBeNull() // no sale: no gift to set
  expect(third).toHaveTextContent('not on Whatnot')
})

test('a long chat shows its first line, how many were left out, and the last ones', async () => {
  const [jess] = doc.slips
  const said = ['congrats! what do you want?', 'the Fitness Ball please', 'lol', 'gl all']
  mount(['orders.view'], {
    ...doc,
    slips: [{ ...jess!, rows: [row({ product: 'No Pick', matched: false, said, saidMore: 2 })] }],
  })
  const [first] = await within(await screen.findByTestId('slip-Jessica88aguirre')).findAllByTestId('slip-row')
  expect(within(first!).getByTestId('slip-said')).toHaveTextContent(
    'Chat: “congrats! what do you want?” · … 2 more … · “the Fitness Ball please” · “lol” · “gl all”',
  )
})

test('"ready to pick only" asks the server for just those slips and says who is left out', async () => {
  const [, tina] = doc.slips
  const fetch = mount(
    ['orders.view'],
    { ...doc, only: 'ready', leftOut: 1, totals: { buyers: 1, items: 1, gifts: 0 }, summary: [{ username: 'Tinalou13699', items: 1, gifts: 0 }], slips: [tina!] },
    '/app/orders/slips/3?only=ready',
  )
  const cover = await screen.findByTestId('slips-cover')
  expect(fetch.mock.calls.map((c) => c[0])).toContain('/api/orders/shows/3/order-slips?only=ready')
  expect(cover).toHaveTextContent('Auction Date: 10-31-2026Ready to pick onlyTotal Buyers: 1')
  expect(screen.getByTestId('slips-sub')).toHaveTextContent('Only the orders that are ready to pick: every item paid and named, picking not started. 1 other buyer of this show is left out')
  expect(screen.queryByTestId('slip-Jessica88aguirre')).toBeNull()
  expect(screen.getByTestId('slip-Tinalou13699')).toBeInTheDocument()
  expect(screen.getByRole('tab', { name: /Ready to pick/ })).toHaveAttribute('aria-selected', 'true')
  expect(screen.getByRole('tab', { name: /Everyone/ })).toHaveTextContent('2')
  expect(screen.getByRole('link', { name: '← Orders' })).toHaveAttribute('href', '/app/orders?view=pack&show=3')
  // the switch is screen-only; the print button prints what is shown
  expect(screen.getByRole('tablist').closest('.no-print')).not.toBeNull()
  expect(screen.getByRole('button', { name: 'Print order slips' })).toBeEnabled()
})

test('the "Ready to pick" count is the server’s: a paid order whose slip still needs a person is not ready', async () => {
  // One of the two buyers has a paid order, but the server found a lot on that slip with no product yet.
  mount(['orders.view'], { ...doc, ready: 0 })
  await screen.findByTestId('slips-cover')
  expect(screen.getByRole('tab', { name: /Ready to pick/ })).toHaveTextContent('0')
  expect(screen.getByRole('tab', { name: /Everyone/ })).toHaveTextContent('2')
})

test('nothing ready to pick: the page says so and the print button waits', async () => {
  mount(['orders.view'], { ...doc, only: 'ready', leftOut: 2, totals: { buyers: 0, items: 0, gifts: 0 }, summary: [], slips: [] }, '/app/orders/slips/3?only=ready')
  expect(await screen.findByText('Nothing ready to pick')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Print order slips' })).toBeDisabled()
  expect(screen.getByRole('tab', { name: /Everyone/ })).toHaveTextContent('2')
})

test('the slips say whether Whatnot\'s orders were read in full, and packing is told whom to ask', async () => {
  const at = new Date(Date.now() - 30 * 60_000).toISOString()
  mount(['orders.view', 'orders.fulfill'], { ...doc, ordersRead: { at, final: false, live: false } })
  const strip = await screen.findByTestId('orders-read')
  expect(strip).toHaveTextContent('These slips may be missing orders.')
  expect(strip).toHaveTextContent('have not been read since it ended')
  // Fulfilment cannot open Review: the line says who can, and links nowhere it cannot go.
  expect(screen.getByTestId('slips-review')).toHaveTextContent('A manager names it in Review')
  expect(screen.queryByRole('link', { name: 'Open Review' })).toBeNull()
})

test('a live show and a fully read show each get their own plain line; a manager can open Review', async () => {
  const at = new Date(Date.now() - 2 * 60_000).toISOString()
  mount(['orders.view', 'review.act'], { ...doc, ordersRead: { at, final: false, live: true } })
  expect(await screen.findByTestId('orders-read')).toHaveTextContent('still on air')
  expect(screen.getByRole('link', { name: 'Open Review' })).toBeInTheDocument()
})

test('a show read in full after it ended says nothing is missing', async () => {
  const at = new Date(Date.now() - 5 * 60_000).toISOString()
  mount(['orders.view'], { ...doc, ordersRead: { at, final: true, live: false } })
  expect(await screen.findByTestId('orders-read')).toHaveTextContent('read in full after the show ended')
})

test('"Ready to pack" asks the server for the Orders tab’s buyers, and says who is left out', async () => {
  const [, tina] = doc.slips
  const fetch = mount(['orders.view'], { ...doc, only: 'pack', leftOut: 1, slips: [tina!] }, '/app/orders/slips/3?only=pack')
  await screen.findByTestId('slip-Tinalou13699')
  expect(fetch.mock.calls.map((c) => c[0])).toContain('/api/orders/shows/3/order-slips?only=pack')
  expect(screen.getByTestId('slips-sub')).toHaveTextContent('Everyone in Ready to pack, one slip per buyer. 1 other buyer of this show is left out: waiting in Need review, or shipped.')
  expect(screen.getByTestId('slips-pack-tab')).toHaveAttribute('aria-selected', 'true')
  expect(screen.getByTestId('slips-cover')).toBeInTheDocument()
})

test("one buyer's slip prints alone, with no cover", async () => {
  const [, tina] = doc.slips
  const fetch = mount(['orders.view'], { ...doc, leftOut: 1, slips: [tina!] }, '/app/orders/slips/3?buyer=Tinalou13699')
  expect(await screen.findByRole('heading', { level: 2 })).toHaveTextContent('Order slip · Tinalou13699')
  expect(fetch.mock.calls.map((c) => c[0])).toContain('/api/orders/shows/3/order-slips?buyer=Tinalou13699')
  expect(screen.getByTestId('slip-Tinalou13699')).toBeInTheDocument()
  expect(screen.queryByTestId('slips-cover')).toBeNull()
  expect(screen.getByRole('button', { name: 'Print order slips' })).toBeEnabled()
})

test('a buyer with more than 4 rows prints a slip per box, each with its own heavy rules', async () => {
  const rows = Array.from({ length: 10 }, (_, i) => row({ saleId: 100 + i, auction: `Quick Hit ${i + 1}` }))
  const big: Doc = {
    ...doc,
    slips: [{ ...doc.slips[1]!, username: 'Bigbuyer', items: 10, rows, boxes: boxesOf(10) }, doc.slips[1]!],
  }
  mount(['orders.view'], big)
  await screen.findByTestId('slips-cover')
  const one = screen.getByTestId('slip-Bigbuyer')
  const two = screen.getByTestId('slip-Bigbuyer-box-2')
  const three = screen.getByTestId('slip-Bigbuyer-box-3')
  expect(within(one).getByRole('heading')).toHaveTextContent('Username: Bigbuyer - 10 Items · Box 1 of 3')
  expect(within(two).getByRole('heading')).toHaveTextContent('Username: Bigbuyer - 10 Items · Box 2 of 3')
  expect(within(three).getByRole('heading')).toHaveTextContent('Box 3 of 3')
  expect(within(one).getAllByTestId('slip-row')).toHaveLength(4)
  expect(within(two).getAllByTestId('slip-row')).toHaveLength(4)
  const last = within(three).getAllByTestId('slip-row')
  expect(last).toHaveLength(2)
  expect(last[0]).toHaveTextContent('Quick Hit 9')
  // every box carries the footer, and the rows keep their order across boxes
  for (const page of [one, two, three]) expect(within(page).getByText('Ready To Ship', { exact: false })).toBeInTheDocument()
  expect(within(two).getAllByTestId('slip-row')[0]).toHaveTextContent('Quick Hit 5')
  // the heavy rule is CSS on each page's own table (`.slips-page .slips-grid tbody tr:nth-child(5n)`)
  expect(one.querySelectorAll('.slips-grid tbody tr')).toHaveLength(4)
  // the cover still has one line per buyer with their full totals
  expect(screen.getByTestId('slips-cover')).toBeInTheDocument()
  // a one-box buyer has no box words
  expect(screen.getByTestId('slip-Tinalou13699')).not.toHaveTextContent('Box')
})
