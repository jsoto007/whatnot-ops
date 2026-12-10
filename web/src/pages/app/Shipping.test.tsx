import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, expect, test, vi } from 'vitest'
import { AuthContext, type AuthState } from '../../auth/context'
import type { Shipping as Doc, ShippingBuyer, ShippingPackage } from '../../lib/api'
import { Shipping } from './Shipping'

const auth = (permissions: string[]): AuthState => ({
  me: {
    user: { id: 1, email: 'm@x.test', name: 'Mia', role: 'manager', disabled: false, createdAt: '', lastLoginAt: null },
    organization: { id: 1, name: 'Demo', slug: 'demo', hostUsername: 'host_shop' },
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

const pack = (over: Partial<ShippingPackage> = {}): ShippingPackage => ({
  id: 11,
  status: 'created',
  items: 3,
  otherItems: 0,
  liveElsewhere: false,
  tracking: null,
  carrier: null,
  labelReady: false,
  dueAt: null,
  holds: [],
  pickup: false,
  url: 'https://www.whatnot.com/dashboard/shipments/1',
  labelRequestedAt: null,
  labelProblem: null,
  askable: false,
  ...over,
})
const buyer = (name: string, state: ShippingBuyer['state'], packages: ShippingPackage[], over: Partial<ShippingBuyer> = {}): ShippingBuyer => ({
  buyer: name,
  items: packages.reduce((n, p) => n + p.items, 0) || 1,
  unplaced: 0,
  packages,
  state,
  orderId: 5,
  orderStatus: 'paid',
  ...over,
})
const doc = (buyers: ShippingBuyer[], over: Partial<Doc> = {}): Doc => {
  const totals: Doc['totals'] = { buyers: buyers.length }
  for (const b of buyers) totals[b.state] = (totals[b.state] ?? 0) + 1
  const labelsToMake = buyers.reduce((n, b) => n + b.packages.filter((p) => p.askable).length, 0)
  return { showId: 7, showDate: '2026-11-07', connected: true, matched: true, mode: 'shadow', show: { title: 'Friday night', status: 'ended', ended: true, complete: true }, buyers, totals, labelsToMake, toMarkShipped: 0, ...over }
}

function open(first: Doc, permissions: string[], after?: Doc) {
  const calls: { method: string; url: string; body: unknown }[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/auth/csrf') return new Response(JSON.stringify({ token: 't' }))
      const method = init?.method ?? 'GET'
      calls.push({ method, url, body: init?.body ? JSON.parse(init.body as string) : undefined })
      return new Response(JSON.stringify(method === 'GET' ? first : (after ?? first)), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }),
  )
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthContext.Provider value={auth(permissions)}>
        <MemoryRouter initialEntries={['/app/orders/shipping/7']}>
          <Routes>
            <Route path="/app/orders/shipping/:showId" element={<Shipping />} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  return calls
}

const ALL = ['orders.view', 'orders.fulfill', 'orders.labels']
afterEach(() => vi.unstubAllGlobals())

test('one row per buyer, each state in words, and no code on the page', async () => {
  open(
    doc([
      buyer('lani808', 'ready', [pack({ askable: true })]),
      buyer('split_sam', 'second', [pack({ id: 12, items: 1, askable: true }), pack({ id: 13, items: 1, askable: true })]),
      buyer('held_hana', 'hold', [pack({ id: 14, holds: ['order_pending_cancellation'] })]),
      buyer('done_dee', 'shipped', [pack({ id: 15, status: 'in_transit', tracking: '9400AAA', carrier: 'USPS', labelReady: true })], { orderStatus: 'shipped' }),
      buyer('later_lee', 'none', [], { unplaced: 1, orderId: null, orderStatus: null }),
    ]),
    ALL,
  )
  const table = await screen.findByTestId('shipping-buyers')
  expect(screen.getByTestId('shipping-state').textContent).toBe('Friday night · 5 buyers · 2 ready for a label · 1 with the carrier · 1 on hold · 1 not packaged yet')
  expect(within(screen.getByTestId('ship-lani808')).getByTestId('ship-state').textContent).toBe('Ready for its label')
  const split = screen.getByTestId('ship-split_sam')
  expect(split.textContent).toContain('More than one package: each has its own label')
  expect(within(split).getAllByTestId('ship-package')).toHaveLength(2)
  expect(screen.getByTestId('ship-held_hana').textContent).toContain('Do not pack: a cancellation is pending')
  expect(screen.getByTestId('ship-done_dee').textContent).toContain('In transit · USPS 9400AAA')
  expect(screen.getByTestId('ship-later_lee').textContent).toContain('Not in a package on Whatnot yet')
  for (const code of ['order_pending_cancellation', 'in_transit', 'label_generated', 'created']) expect(table.textContent).not.toContain(code)
  // One label per package: the buyer in two packages gets two.
  expect(screen.getByTestId('shipping-make-labels').textContent).toBe('Make 3 labels')
})

test('making labels asks first, says what it closes, and posts the confirmation', async () => {
  const ready = doc([buyer('lani808', 'ready', [pack({ askable: true })]), buyer('kat.c', 'ready', [pack({ id: 12, askable: true })])])
  const calls = open(ready, ALL, { ...ready, requested: 2 })
  const confirm = vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true)
  vi.stubGlobal('confirm', confirm)
  fireEvent.click(await screen.findByTestId('shipping-make-labels'))
  expect(confirm.mock.calls[0]![0]).toContain("closes its buyer's bundle")
  expect(confirm.mock.calls[0]![0]).toContain('cannot be undone')
  expect(calls.filter((c) => c.method === 'POST')).toEqual([]) // said no: nothing sent
  fireEvent.click(screen.getByTestId('shipping-make-labels'))
  await waitFor(() => expect(screen.getByTestId('shipping-note').textContent).toContain('Asked Whatnot for 2 labels'))
  expect(calls.find((c) => c.method === 'POST')).toEqual({ method: 'POST', url: '/api/shipping/shows/7/labels', body: { confirm: true } })
})

test('while the show is live labels cannot be made, and the page says why', async () => {
  open(doc([buyer('lani808', 'wait', [pack()])], { show: { title: 'Friday night', status: 'live', ended: false, complete: false } }), ALL)
  expect((await screen.findByTestId('shipping-live')).textContent).toContain('Labels wait until it does')
  expect((screen.getByTestId('shipping-make-labels') as HTMLButtonElement).disabled).toBe(true)
})

test('a label that is ready prints from Whatnot; a refused one says why', async () => {
  open(
    doc([
      buyer('lani808', 'labelled', [pack({ status: 'label_generated', labelReady: true, tracking: '9400AAA', carrier: 'USPS', dueAt: '2026-11-10T06:00:00Z' })]),
      buyer('kat.c', 'ready', [pack({ id: 12, labelProblem: 'no_permission', labelRequestedAt: new Date().toISOString() })]),
      buyer('newbie', 'ready', [pack({ id: 13, labelRequestedAt: new Date().toISOString() })]),
    ]),
    ALL,
  )
  const row = await screen.findByTestId('ship-lani808')
  expect(within(row).getByTestId('ship-print').getAttribute('href')).toBe('/api/shipping/shipments/11/label.pdf')
  expect(row.textContent).toContain('Ship by')
  expect(screen.getByTestId('ship-kat.c').textContent).toContain('may not make labels yet')
  expect(screen.getByTestId('ship-newbie').textContent).toContain('Whatnot is making it')
  expect(within(screen.getByTestId('ship-kat.c')).queryByTestId('ship-print')).toBeNull()
})

test('a packer prints and marks shipped but cannot make labels; a viewer only looks', async () => {
  const d = doc([buyer('lani808', 'shipped', [pack({ status: 'dropped_off', labelReady: true })])], { toMarkShipped: 1 })
  const calls = open(d, ['orders.view', 'orders.fulfill'], { ...d, toMarkShipped: 0, marked: 1 })
  fireEvent.click(await screen.findByTestId('shipping-mark-shipped'))
  await waitFor(() => expect(screen.getByTestId('shipping-note').textContent).toBe('1 order marked shipped.'))
  expect(calls.some((c) => c.url === '/api/shipping/shows/7/mark-shipped')).toBe(true)
  expect(screen.queryByTestId('shipping-make-labels')).toBeNull()
})

test('a viewer sees packages and no buttons or print links', async () => {
  open(doc([buyer('lani808', 'labelled', [pack({ status: 'label_generated', labelReady: true })])], { toMarkShipped: 1 }), ['orders.view'])
  await screen.findByTestId('shipping-buyers')
  for (const id of ['shipping-refresh', 'shipping-make-labels', 'shipping-mark-shipped', 'ship-print']) expect(screen.queryByTestId(id)).toBeNull()
})

test('not connected, or not matched to a Whatnot show, says what to do', async () => {
  open({ showId: 7, connected: false, matched: false, buyers: [], totals: {} }, ALL)
  expect((await screen.findByTestId('shipping-state')).textContent).toContain('Not connected to Whatnot')
})

test('the button counts what the server will send, not the buyers who look ready', async () => {
  // Two ready buyers, but one label was asked for a minute ago: one to make.
  open(doc([buyer('lani808', 'ready', [pack({ askable: true })]), buyer('kat.c', 'ready', [pack({ id: 12, labelRequestedAt: new Date().toISOString() })])]), ALL)
  expect((await screen.findByTestId('shipping-make-labels')).textContent).toBe('Make 1 label')
  expect(screen.getByTestId('shipping-state').textContent).toContain('2 ready for a label')
})

test("until the show's final list is read nobody is ready, and the page says what to press", async () => {
  open(doc([buyer('lani808', 'reading', [pack()])], { show: { title: 'Friday night', status: 'ended', ended: true, complete: false } }), ALL)
  expect((await screen.findByTestId('shipping-reading')).textContent).toContain('Read again from Whatnot')
  expect(within(screen.getByTestId('ship-lani808')).getByTestId('ship-state').textContent).toBe("Waiting for the show's final list from Whatnot")
  expect((screen.getByTestId('shipping-make-labels') as HTMLButtonElement).disabled).toBe(true)
})

test('pickups, unknown statuses and unconfirmed requests each read in words', async () => {
  open(
    doc([
      buyer('pat', 'pickup', [pack({ pickup: true })]),
      buyer('odd', 'other', [pack({ id: 12, status: 'label_pending' })]),
      buyer('maybe', 'ready', [pack({ id: 13, labelProblem: 'unknown', labelRequestedAt: new Date().toISOString() })]),
    ]),
    ALL,
  )
  expect((await screen.findByTestId('ship-pat')).textContent).toContain('Pickup: no label needed')
  expect(screen.getByTestId('ship-odd').textContent).toContain('Check this package in Seller Hub')
  expect(screen.getByTestId('ship-odd').textContent).not.toContain('label_pending')
  expect(screen.getByTestId('ship-maybe').textContent).toContain('did not confirm it took the request')
  expect(screen.getByTestId('shipping-make-labels').textContent).toBe('No labels to make')
})

test('an order cancelled in a labelled package says so on the package', async () => {
  open(
    doc([
      buyer('lani808', 'labelled', [pack({ status: 'label_generated', items: 2, cancelledItems: 1 })]),
      buyer('kat', 'labelled', [pack({ id: 12, status: 'label_generated', items: 0, cancelledItems: 2 })]),
      buyer('mo', 'labelled', [pack({ id: 13, status: 'label_generated', items: 0, otherItems: 2, cancelledItems: 1 })]),
    ]),
    ALL,
  )
  const lani = await screen.findByTestId('ship-lani808')
  expect(within(lani).getByTestId('ship-cancelled').textContent).toBe('1 item in this package was cancelled, and its label may still list it. Take it out of the box if it is there.')
  expect(within(screen.getByTestId('ship-kat')).getByTestId('ship-cancelled').textContent).toBe('Everything in this package was cancelled. Do not ship it.')
  // The parcel still holds another show's paid items: it ships, minus the cancelled one.
  expect(within(screen.getByTestId('ship-mo')).getByTestId('ship-cancelled').textContent).toBe('1 item in this package was cancelled, and its label may still list it. Take it out of the box if it is there.')
})

test('a parcel shared with a show that is live now waits, and says so', async () => {
  open(doc([buyer('lani808', 'shared', [pack({ otherItems: 1, liveElsewhere: true })])]), ALL)
  const row = await screen.findByTestId('ship-lani808')
  expect(within(row).getByTestId('ship-state').textContent).toBe('Bundle still filling: this buyer is in another show that is live now')
  expect(row.textContent).toContain('wait for it to end before making the label')
  expect(screen.getByTestId('shipping-make-labels').textContent).toBe('No labels to make')
})

// ---------- "Print labels": the show's labels not printed yet, as one PDF ----------

/** The page with a server that answers "Print labels" with a PDF and the counts in its headers. */
function openForPrinting(first: Doc, after: Doc, answer: () => Response) {
  const calls: { method: string; url: string; body: unknown }[] = []
  let printed = false
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/auth/csrf') return new Response(JSON.stringify({ token: 't' }))
      const method = init?.method ?? 'GET'
      calls.push({ method, url, body: init?.body ? JSON.parse(init.body as string) : undefined })
      if (url.endsWith('/labels/print')) {
        const r = answer()
        printed = printed || r.ok
        return r
      }
      return new Response(JSON.stringify(printed ? after : first), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }),
  )
  const tab = { location: { href: '' }, close: vi.fn() }
  const opened = vi.fn(() => tab)
  vi.stubGlobal('open', opened)
  URL.createObjectURL = vi.fn(() => 'blob:labels')
  URL.revokeObjectURL = vi.fn()
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthContext.Provider value={auth(['orders.view', 'orders.fulfill'])}>
        <MemoryRouter initialEntries={['/app/orders/shipping/7']}>
          <Routes>
            <Route path="/app/orders/shipping/:showId" element={<Shipping />} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  return { calls, tab, opened }
}
const pdf = (printed: number, failed: number, left: number) =>
  new Response(new Blob(['%PDF-1.4']), { status: 200, headers: { 'Content-Type': 'application/pdf', 'X-Labels-Printed': String(printed), 'X-Labels-Failed': String(failed), 'X-Labels-Left': String(left) } })
const labelled = (id: number, over: Partial<ShippingPackage> = {}) => pack({ id, status: 'label_generated', labelReady: true, tracking: '9400', ...over })

test('"Print labels" opens the show’s unprinted labels as one PDF, and says what is still to print', async () => {
  localStorage.clear()
  const before = doc([buyer('buyer_a', 'labelled', [labelled(11)]), buyer('buyer_b', 'labelled', [labelled(12)]), buyer('buyer_c', 'labelled', [labelled(13)])], { labelsToPrint: 3, labelsPrinted: 0 })
  const after = doc(
    [buyer('buyer_a', 'labelled', [labelled(11, { printedAt: '2026-11-08T03:40:00Z' })]), buyer('buyer_b', 'labelled', [labelled(12, { printedAt: '2026-11-08T03:40:00Z' })]), buyer('buyer_c', 'labelled', [labelled(13)])],
    { labelsToPrint: 1, labelsPrinted: 2 },
  )
  const { calls, tab, opened } = openForPrinting(before, after, () => pdf(2, 1, 1))
  const button = await screen.findByTestId('shipping-print-labels')
  expect(button).toHaveTextContent('Print 3 labels')
  // Nothing is printed yet: no "printed" line, and each row offers a first print.
  expect(screen.queryByTestId('ship-printed')).toBeNull()
  expect(screen.getAllByTestId('ship-print')[0]).toHaveTextContent('Print label and slip')

  fireEvent.click(button)
  await waitFor(() => expect(calls.filter((c) => c.method === 'POST')).toEqual([{ method: 'POST', url: '/api/shipping/shows/7/labels/print', body: { slips: true } }]))
  // The tab was opened in the click (so the browser allows it) and then given the PDF.
  expect(opened).toHaveBeenCalledWith('', '_blank')
  await waitFor(() => expect(tab.location.href).toBe('blob:labels'))
  expect(await screen.findByTestId('shipping-note')).toHaveTextContent('Opened 2 labels to print. Whatnot did not send 1 label: try again in a minute. 1 label is still to print.')
  // A way back to the PDF if its tab was closed before printing.
  expect(screen.getByTestId('shipping-open-pdf')).toHaveAttribute('href', 'blob:labels')
  // The page reads the show again: two rows say when they were printed and offer a reprint.
  await waitFor(() => expect(screen.getAllByTestId('ship-printed')).toHaveLength(2))
  expect(screen.getByTestId('shipping-print-labels')).toHaveTextContent('Print 1 label')
  expect(within(screen.getByTestId('ship-buyer_a')).getByTestId('ship-print')).toHaveTextContent('Print label and slip again')
  expect(within(screen.getByTestId('ship-buyer_c')).getByTestId('ship-print')).toHaveTextContent(/^Print label and slip$/)
})

test('Whatnot’s packing slips can be left out, and the choice is kept on this laptop', async () => {
  localStorage.clear()
  const d = doc([buyer('buyer_a', 'labelled', [labelled(11)])], { labelsToPrint: 1, labelsPrinted: 0 })
  const { calls } = openForPrinting(d, d, () => pdf(1, 0, 0))
  const box = await screen.findByRole('checkbox', { name: /Print Whatnot’s packing slip with each label/ })
  expect(box).toBeChecked()
  fireEvent.click(box)
  expect(localStorage.getItem('wn.labelSlips')).toBe('no')
  fireEvent.click(screen.getByTestId('shipping-print-labels'))
  await waitFor(() => expect(calls.find((c) => c.method === 'POST')?.body).toEqual({ slips: false }))
})

test('when the labels cannot be had, the page says why and the empty tab is closed', async () => {
  localStorage.clear()
  const d = doc([buyer('buyer_a', 'labelled', [labelled(11)])], { labelsToPrint: 1, labelsPrinted: 0 })
  const { tab } = openForPrinting(d, d, () => new Response(JSON.stringify({ error: 'Whatnot did not send the labels. Try again in a minute.' }), { status: 409, headers: { 'Content-Type': 'application/json' } }))
  fireEvent.click(await screen.findByTestId('shipping-print-labels'))
  expect(await screen.findByText('Whatnot did not send the labels. Try again in a minute.')).toBeInTheDocument()
  expect(tab.close).toHaveBeenCalled()
  expect(tab.location.href).toBe('')
  expect(screen.getByTestId('shipping-print-labels')).toBeEnabled()
})

test('once every label is printed the button is gone and the page says so', async () => {
  const d = doc([buyer('buyer_a', 'labelled', [labelled(11, { printedAt: '2026-11-08T03:40:00Z' })])], { labelsToPrint: 0, labelsPrinted: 1 })
  openForPrinting(d, d, () => pdf(0, 0, 0))
  expect(await screen.findByTestId('shipping-print-state')).toHaveTextContent('Every label of this show has been printed (1). One can be printed again from its row.')
  expect(screen.queryByTestId('shipping-print-labels')).toBeNull()
})

test('a viewer is not offered "Print labels"', async () => {
  const d = doc([buyer('buyer_a', 'labelled', [labelled(11)])], { labelsToPrint: 1, labelsPrinted: 0 })
  open(d, ['orders.view'])
  await screen.findByTestId('shipping-buyers')
  expect(screen.queryByTestId('shipping-print-labels')).toBeNull()
  expect(screen.queryByTestId('shipping-print-state')).toBeNull()
})

// ---------- Javier's calls, 2026-11-19 ----------

test('a printed label can be marked not printed in one click, and is back with the labels to print', async () => {
  const before = doc([buyer('buyer_a', 'labelled', [labelled(11, { printedAt: '2026-11-08T03:40:00Z' })]), buyer('buyer_b', 'labelled', [labelled(12, { printedAt: '2026-11-08T03:40:00Z' })])], {
    labelsToPrint: 0,
    labelsPrinted: 2,
  })
  const after = doc([buyer('buyer_a', 'labelled', [labelled(11)]), buyer('buyer_b', 'labelled', [labelled(12, { printedAt: '2026-11-08T03:40:00Z' })])], { labelsToPrint: 1, labelsPrinted: 1 })
  const calls: { method: string; url: string; body: unknown }[] = []
  let undone = false
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/auth/csrf') return new Response(JSON.stringify({ token: 't' }))
      const method = init?.method ?? 'GET'
      calls.push({ method, url, body: init?.body ? JSON.parse(init.body as string) : undefined })
      if (method === 'POST') {
        undone = true
        return new Response(JSON.stringify({ id: 11, changed: true }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      }
      return new Response(JSON.stringify(undone ? after : before), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }),
  )
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthContext.Provider value={auth(['orders.view', 'orders.fulfill'])}>
        <MemoryRouter initialEntries={['/app/orders/shipping/7']}>
          <Routes>
            <Route path="/app/orders/shipping/:showId" element={<Shipping />} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  const row = await screen.findByTestId('ship-buyer_a')
  expect(screen.queryByTestId('shipping-print-labels')).toBeNull()
  // One click: no question asked.
  const confirm = vi.fn(() => true)
  vi.stubGlobal('confirm', confirm)
  fireEvent.click(within(row).getByTestId('ship-unprint'))
  await waitFor(() => expect(calls.filter((c) => c.method === 'POST')).toEqual([{ method: 'POST', url: '/api/shipping/shipments/11/not-printed', body: {} }]))
  expect(confirm).not.toHaveBeenCalled()
  expect(await screen.findByTestId('shipping-note')).toHaveTextContent('Marked not printed. It prints with the next Print labels.')
  // The page reads the show again: that label is to print again, the other is still printed.
  expect(await screen.findByTestId('shipping-print-labels')).toHaveTextContent('Print 1 label')
  expect(within(screen.getByTestId('ship-buyer_a')).queryByTestId('ship-printed')).toBeNull()
  expect(within(screen.getByTestId('ship-buyer_a')).queryByTestId('ship-unprint')).toBeNull()
  expect(within(screen.getByTestId('ship-buyer_b')).getByTestId('ship-unprint')).toHaveTextContent('Not printed')
})

test('a viewer is not offered "Not printed"', async () => {
  open(doc([buyer('buyer_a', 'labelled', [labelled(11, { printedAt: '2026-11-08T03:40:00Z' })])], { labelsToPrint: 0, labelsPrinted: 1 }), ['orders.view'])
  expect(await screen.findByTestId('ship-printed')).toBeInTheDocument()
  expect(screen.queryByTestId('ship-unprint')).toBeNull()
})

test('buyers Whatnot has no parcel for are their own group, told what to do in Seller Hub', async () => {
  open(
    doc([
      buyer('lani808', 'ready', [pack({ askable: true })]),
      buyer('lone_lou', 'no_parcel', [], { items: 2, unplaced: 2, orderId: 6 }),
      buyer('kat.c', 'ready', [pack({ id: 12, askable: true })]),
      buyer('part_pam', 'no_parcel', [pack({ id: 13, items: 1 })], { items: 2, unplaced: 1, orderId: 8 }),
      buyer('later_lee', 'none', [], { unplaced: 1, orderId: null, orderStatus: null }),
    ]),
    ALL,
  )
  const group = await screen.findByTestId('shipping-no-parcel')
  expect(group.textContent).toContain('No parcel on Whatnot')
  expect(group.textContent).toContain('Create it in Seller Hub, then press Read again from Whatnot.')
  // Only those buyers, in the server's order; the others stay in the main list.
  expect(within(group).getAllByRole('row').slice(1).map((r) => r.getAttribute('data-testid'))).toEqual(['ship-lone_lou', 'ship-part_pam'])
  const main = screen.getByTestId('shipping-buyers')
  expect(within(main).getAllByRole('row').slice(1).map((r) => r.getAttribute('data-testid'))).toEqual(['ship-lani808', 'ship-kat.c', 'ship-later_lee'])
  expect(within(screen.getByTestId('ship-lone_lou')).getByTestId('ship-state').textContent).toBe('No parcel on Whatnot')
  expect(within(screen.getByTestId('ship-lone_lou')).getByTestId('ship-no-parcel').textContent).toBe('Whatnot has no parcel for this buyer yet. Create it in Seller Hub, then press Read again from Whatnot.')
  expect(within(screen.getByTestId('ship-part_pam')).getByTestId('ship-no-parcel').textContent).toBe("Whatnot has no parcel for 1 of this buyer's items yet. Create it in Seller Hub, then press Read again from Whatnot.")
  // Still only "not packaged yet" while the parcel may just not be read.
  expect(within(screen.getByTestId('ship-later_lee')).getByTestId('ship-state').textContent).toBe('Not in a package on Whatnot yet')
  expect(within(screen.getByTestId('ship-later_lee')).queryByTestId('ship-no-parcel')).toBeNull()
  expect(screen.getByTestId('shipping-state').textContent).toBe('Friday night · 5 buyers · 2 ready for a label · 2 with no parcel on Whatnot · 1 not packaged yet')
  expect(screen.getByTestId('shipping-make-labels').textContent).toBe('Make 2 labels')
  expect(document.body.textContent).not.toContain('no_parcel')
})

test('a buyer with an open parcel and a paid item whose only parcel was cancelled is told to check it in Seller Hub, and gets no label', async () => {
  // As the server sends it: the cancelled parcel is still listed with its item, and that item counts as in no parcel.
  open(
    doc([
      buyer('kat.c', 'ready', [pack({ id: 12, items: 1, askable: true })]),
      buyer('part_pat', 'no_parcel', [pack({ id: 14, items: 1 }), pack({ id: 15, items: 1, status: 'cancelled' })], { items: 2, unplaced: 1, orderId: 9 }),
    ]),
    ALL,
  )
  const group = await screen.findByTestId('shipping-no-parcel')
  expect(within(group).getAllByRole('row').slice(1).map((r) => r.getAttribute('data-testid'))).toEqual(['ship-part_pat'])
  const row = screen.getByTestId('ship-part_pat')
  expect(within(row).getByTestId('ship-no-parcel').textContent).toBe(
    "Whatnot cancelled the parcel for 1 of this buyer's items and made no other. Check that parcel in Seller Hub before packing: it may have left already. If it did not, create a new parcel there, then press Read again from Whatnot.",
  )
  expect(within(row).getAllByTestId('ship-package').map((p) => p.firstElementChild?.textContent)).toEqual(['No label yet · 1 item', 'Cancelled · 1 item'])
  expect(screen.getByTestId('shipping-make-labels').textContent).toBe('Make 1 label')
})

test('a parcel Whatnot cancelled as stuck in tracking is never called missing: it may have left', async () => {
  // PR 80 verifier probe p6: one parcel delivered, the other paid item's only parcel cancelled_tracking_stuck.
  open(
    doc([
      buyer('stuck_sam', 'no_parcel', [pack({ id: 16, items: 1, status: 'delivered', tracking: '9400AAA' }), pack({ id: 17, items: 1, status: 'cancelled_tracking_stuck' })], { items: 2, unplaced: 1 }),
      buyer('gone_gus', 'no_parcel', [pack({ id: 18, items: 1, status: 'cancelled_not_shipped' })], { items: 1, unplaced: 1, orderId: 6 }),
      buyer('mixed_max', 'no_parcel', [pack({ id: 19, items: 1, status: 'cancelled' }), pack({ id: 20, items: 1 })], { items: 3, unplaced: 2, orderId: 7 }),
    ]),
    ALL,
  )
  const group = await screen.findByTestId('shipping-no-parcel')
  expect(group.textContent).not.toContain('Create the parcel in Seller Hub')
  const words = (name: string) => within(screen.getByTestId(`ship-${name}`)).getByTestId('ship-no-parcel').textContent
  expect(words('stuck_sam')).toBe(
    "Whatnot cancelled the parcel for 1 of this buyer's items and made no other. Check that parcel in Seller Hub before packing: it may have left already. If it did not, create a new parcel there, then press Read again from Whatnot.",
  )
  expect(words('gone_gus')).toBe(
    'Whatnot cancelled the parcel for this buyer and made no other. Check that parcel in Seller Hub before packing: it may have left already. If it did not, create a new parcel there, then press Read again from Whatnot.',
  )
  // One item only in a cancelled parcel, one in none at all.
  expect(words('mixed_max')).toBe(
    "Whatnot cancelled the parcel for 1 of this buyer's items and made no other, and has no parcel for 1 more item yet. Check that parcel in Seller Hub before packing: it may have left already. If it did not, create a new parcel there, then press Read again from Whatnot.",
  )
  expect(within(screen.getByTestId('ship-stuck_sam')).getAllByTestId('ship-package').map((p) => p.firstElementChild?.textContent?.split(' · ').slice(0, 2).join(' · '))).toEqual(['Delivered · 1 item', 'Cancelled · 1 item'])
  expect(document.body.textContent).not.toContain('cancelled_')
  expect(document.body.textContent).not.toContain('no_parcel')
})

test('before the final read, an item only in a cancelled package is said so, not "not in a package"', async () => {
  open(doc([buyer('wait_wes', 'reading', [pack({ id: 21, items: 1 }), pack({ id: 22, items: 1, status: 'cancelled' })], { items: 2, unplaced: 1 })], { show: { title: 'Friday night', status: 'ended', ended: true, complete: false } }), ALL)
  const row = await screen.findByTestId('ship-wait_wes')
  expect(within(row).getByTestId('ship-state').textContent).toBe("Waiting for the show's final list from Whatnot")
  expect(row.textContent).toContain('1 item is only in a package Whatnot cancelled')
  expect(row.textContent).not.toContain('not in a package yet')
  expect(within(row).queryByTestId('ship-no-parcel')).toBeNull()
})

test('a blocked pop-up asks nothing of the server: no label is marked printed with nothing on screen', async () => {
  localStorage.clear()
  const d = doc([buyer('buyer_a', 'labelled', [labelled(11)])], { labelsToPrint: 1, labelsPrinted: 0 })
  const { calls, opened } = openForPrinting(d, d, () => pdf(1, 0, 0))
  opened.mockReturnValue(null as never)
  fireEvent.click(await screen.findByTestId('shipping-print-labels'))
  expect(await screen.findByText(/The browser blocked the new tab for the labels/)).toBeInTheDocument()
  expect(calls.filter((c) => c.method === 'POST')).toEqual([])
  expect(screen.getByTestId('shipping-print-labels')).toHaveTextContent('Print 1 label')
})
