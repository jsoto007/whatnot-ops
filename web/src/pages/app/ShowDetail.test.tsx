import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router'
import { AuthContext, type AuthState } from '../../auth/context'
import type { ChatMessage, Product, Sale, SaleMode, Show } from '../../lib/api'
import { CHAT_SEARCH_MS, ShowDetail } from './ShowDetail'

const auth: AuthState = {
  me: {
    user: { id: 1, email: 'v@x.test', name: 'Vera Viewer', role: 'viewer', disabled: false, createdAt: '', lastLoginAt: null },
    organization: { id: 1, name: 'Demo Card Shop', slug: 'demo', hostUsername: 'host_shop' },
    permissions: ['shows.view'],
  },
  loading: false,
  signupsOpen: false,
  signupAdminOnly: false,
  setupCodeRequired: false,
  can: (p) => auth.me!.permissions.includes(p),
  setMe: () => {},
  logout: async () => {},
}

const sale = (over: Partial<Sale>): Sale => ({
  id: 1,
  showId: 3,
  showDate: '2026-10-24',
  buyer: 'jess_pulls',
  sku: { id: 4, code: 'HOLO', name: '', productName: 'Holo slab' },
  item: 'Holo slab',
  quantity: 1,
  priceCents: 1500,
  auctionType: '',
  status: 'reserved',
  statusReason: null,
  flagged: false,
  giftCount: 0,
  orderId: null,
  externalOrderId: null,
  paidAt: null,
  seq: 29,
  rawText: 'jess_pulls won the auction for Holo slab for $15.00',
  source: 'player',
  wonAt: '2026-10-25T01:38:05Z',
  chat: [],
  createdAt: '2026-10-25T01:38:06Z',
  ...over,
})

function mount(sales: Sale[]) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => (url.endsWith('/sales') ? new Response(JSON.stringify({ sales }), { status: 200 }) : new Response('{}', { status: 404 }))),
  )
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={auth}>
        <MemoryRouter initialEntries={['/app/shows/3']}>
          <Routes>
            <Route path="/app/shows/:id" element={<ShowDetail />} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

test('a sale shows when it was won, in Central time, and opens what the winner said', async () => {
  mount([
    sale({
      chat: [
        { seq: 30, username: 'jess_pulls', body: 'can I get the Mega bundle instead? $60', capturedAt: '2026-10-25T01:38:35Z', role: 'buyer', after: true, namesLot: false },
        { seq: 31, username: 'host_shop', body: 'jess_pulls sure, swapping you to Mega', capturedAt: '2026-10-25T01:39:05Z', role: 'host', after: true, namesLot: false },
      ],
    }),
    sale({ id: 2, buyer: 'kat.c', seq: 40, wonAt: null, chat: [] }),
  ])
  expect(await screen.findByTestId('won-at-1')).toHaveTextContent('8:38:05 PM')
  expect(screen.getByTestId('won-at-2')).toHaveTextContent('—')
  expect(screen.queryByTestId('chat-toggle-2')).toBeNull()

  const toggle = screen.getByTestId('chat-toggle-1')
  expect(toggle).toHaveTextContent('2 lines')
  expect(toggle).toHaveAttribute('aria-expanded', 'false')
  fireEvent.click(toggle)
  const panel = screen.getByTestId('sale-chat-1')
  expect(panel).toHaveTextContent('Recorded: Holo slab at $15.00')
  expect(within(panel).getByText('can I get the Mega bundle instead? $60')).toBeInTheDocument()
  expect(panel).toHaveTextContent('host_shop · host')
  expect(panel.querySelector('.chat-line.hit')).toHaveTextContent('jess_pulls · winner')

  fireEvent.click(toggle)
  expect(screen.queryByTestId('sale-chat-1')).toBeNull()
})

test('Chat search asks the server once per pause in typing, and keeps the last results up meanwhile', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  try {
    const line = (id: number, body: string): ChatMessage => ({ id, seq: id, username: 'u', body, rawText: 'u ' + body, capturedAt: '2026-10-25T01:38:05Z' })
    const reply = (messages: ChatMessage[]) => new Response(JSON.stringify({ total: messages.length, messages }), { status: 200 })
    const asked: string[] = []
    let answer: (r: Response) => void = () => {}
    vi.stubGlobal(
      'fetch',
      vi.fn((url: string) => {
        if (!url.includes('/messages')) return Promise.resolve(new Response('{}', { status: 404 }))
        const q = new URL(url, 'http://ops.test').searchParams.get('q') ?? ''
        asked.push(q)
        if (!q) return Promise.resolve(reply([line(1, 'hello from the show')]))
        return new Promise<Response>((r) => (answer = r)) // held until the test answers
      }),
    )
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <AuthContext.Provider value={auth}>
          <MemoryRouter initialEntries={['/app/shows/3?tab=messages']}>
            <Routes>
              <Route path="/app/shows/:id" element={<ShowDetail />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
    await act(() => vi.advanceTimersByTimeAsync(10))
    expect(screen.getByText('hello from the show')).toBeInTheDocument()
    expect(asked).toEqual([''])

    // Nine keystrokes, faster than the pause: nothing sent yet.
    const box = screen.getByLabelText('Search messages')
    let typed = ''
    for (const ch of 'jsmith_88') {
      typed += ch
      fireEvent.change(box, { target: { value: typed } })
      await act(() => vi.advanceTimersByTimeAsync(100))
    }
    expect(asked).toEqual([''])
    await act(() => vi.advanceTimersByTimeAsync(CHAT_SEARCH_MS))
    expect(asked).toEqual(['', 'jsmith_88'])
    expect(qc.getQueryCache().findAll({ queryKey: ['messages'] })).toHaveLength(2)
    // While the answer is on its way the last results stay up, not an empty list.
    expect(screen.getByText('hello from the show')).toBeInTheDocument()

    answer(reply([line(2, 'jsmith_88 I will take it')]))
    await act(() => vi.advanceTimersByTimeAsync(10))
    expect(screen.getByText('jsmith_88 I will take it')).toBeInTheDocument()
    expect(screen.queryByText('hello from the show')).toBeNull()
  } finally {
    vi.useRealTimers()
  }
})

test('Parse now says so when the show is already being parsed (409)', async () => {
  const busy = 'This show is being parsed right now. Try again in a few seconds.'
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith('/parse') && init?.method === 'POST') return new Response(JSON.stringify({ error: busy }), { status: 409 })
      if (url.endsWith('/sales')) return new Response(JSON.stringify({ sales: [] }), { status: 200 })
      return new Response('{}', { status: url.endsWith('/csrf') ? 200 : 404 })
    }),
  )
  const manager: AuthState = { ...auth, can: (p) => p === 'shows.view' || p === 'review.act' }
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={manager}>
        <MemoryRouter initialEntries={['/app/shows/3']}>
          <Routes>
            <Route path="/app/shows/:id" element={<ShowDetail />} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  fireEvent.click(await screen.findByTestId('parse-now'))
  expect(await screen.findByTestId('parse-error')).toHaveTextContent(busy)
})

const showRow = { id: 3, key: 'k', date: '2026-11-12', startedAt: '2026-11-13T05:29:00Z', updatedAt: '2026-11-13T06:29:00Z', sourceUrl: null, messageCount: 9, title: null, recorded: true }
const spot = (code: string, over: Record<string, unknown> = {}) => ({ spot: code, number: Number(code.slice(1)), skuId: null, code: null, name: null, inUse: false, quantity: null, ...over })
const holo = { skuId: 4, code: 'HOLO', name: 'Holo slab Charizard', inUse: true }
const products = [{ id: 1, name: 'Holo slab', notes: null, active: true, skus: [{ id: 4, productId: 1, code: 'HOLO', name: 'Charizard', active: true, available: 3, onHand: 3, reserved: 0, aliases: [] }] }]

function mountShelves(path: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={{ ...auth, can: () => true }}>
        <MemoryRouter initialEntries={[path]}>
          <Routes>
            <Route path="/app/shows/:id" element={<ShowDetail />} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

test('a show with no shelves says so; a manager lays out a unit, a product and its count', async () => {
  const saved: unknown[] = []
  let layout = { version: 0, units: [] as unknown[] }
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/auth/csrf') return new Response(JSON.stringify({ token: 't' }), { status: 200 })
      if (url === '/api/shows/3/shelves/layout' && init?.method === 'PUT') {
        saved.push(JSON.parse(String(init.body)))
        layout = { version: 1, units: [{ letter: 'A', shelves: [[spot('A1'), spot('A2', { ...holo, quantity: 2 }), spot('A3'), spot('A4')]] }] }
        return new Response(JSON.stringify({ layout }), { status: 200 })
      }
      if (url === '/api/shows/3/shelves') return new Response(JSON.stringify({ shelves: [], canCopy: false, layout, hasWins: false, typedSpots: [] }), { status: 200 })
      if (url === '/api/products') return new Response(JSON.stringify({ products }), { status: 200 })
      if (url === '/api/shows/3') return new Response(JSON.stringify({ show: showRow, stats: {}, noShelves: layout.units.length === 0 }), { status: 200 })
      return new Response('{}', { status: 404 })
    }),
  )
  mountShelves('/app/shows/3')
  // The header reads in the shop's zone, like every other time on the page (live show, 2026-11-13).
  expect(await screen.findByText(/^Started 11:29\sPM/)).toBeInTheDocument()
  expect(await screen.findByTestId('no-shelves')).toHaveTextContent('This show has no shelves laid out.')
  fireEvent.click(screen.getByRole('button', { name: 'Lay out the shelves' }))
  expect(await screen.findByText(/No shelving units yet/)).toBeInTheDocument()

  fireEvent.click(screen.getByRole('button', { name: 'Add unit' }))
  // A new unit: one shelf of four spots, numbered from the top shelf, left to right.
  expect(screen.getAllByRole('button', { name: /^A\d: empty/ }).map((b) => b.getAttribute('aria-label')?.slice(0, 2))).toEqual(['A1', 'A2', 'A3', 'A4'])
  fireEvent.click(screen.getByRole('button', { name: 'A2: empty, add a product' }))
  const box = await screen.findByRole('combobox', { name: 'Product on spot A2' })
  fireEvent.focus(box)
  fireEvent.change(box, { target: { value: 'holo' } })
  fireEvent.click(await screen.findByRole('option', { name: /Holo slab/ }))
  fireEvent.click(screen.getByRole('button', { name: 'One more' }))
  fireEvent.click(screen.getByRole('button', { name: 'One more' }))
  expect(screen.getByTestId('shelf-version')).toHaveTextContent('NOT SAVED')
  fireEvent.click(screen.getByRole('button', { name: 'Save shelves' }))

  expect(await screen.findByRole('button', { name: 'A2: Holo slab Charizard, 2 on the spot' })).toBeInTheDocument()
  // The whole layout, with the version it read: an empty spot carries no count.
  expect(saved).toEqual([{ version: 0, units: [{ letter: 'A', shelves: [[null, { skuId: 4, quantity: 2 }, null, null]] }] }])
  expect(screen.getByTestId('shelf-version')).toHaveTextContent('SAVED · V1')
})

test("copying units says beforehand which letter each will have, and the server's answer is shown", async () => {
  const posts: unknown[] = []
  const shopLayout = {
    version: 2,
    units: [
      { letter: 'A', shelves: [[spot('A1', holo), spot('A2')], [spot('A3')]] },
      { letter: 'C', shelves: [[spot('C1')]] },
    ],
  }
  let layout = { version: 1, units: [{ letter: 'A', shelves: [[spot('A1')]] }, { letter: 'B', shelves: [[spot('B1')]] }] }
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/auth/csrf') return new Response(JSON.stringify({ token: 't' }), { status: 200 })
      if (url === '/api/shelves/copy' && init?.method === 'POST') {
        posts.push(JSON.parse(String(init.body)))
        layout = { version: 2, units: [...layout.units, { letter: 'D', shelves: [[spot('D1'), spot('D2')], [spot('D3')]] }, { letter: 'C', shelves: [[spot('C1')]] }] }
        return new Response(JSON.stringify({ layout, came: 2 }), { status: 200 })
      }
      if (url === '/api/shelves/sources') {
        const sources = [
          { kind: 'shop', units: 2, letters: ['A', 'C'] },
          { kind: 'show', showId: 2, date: '2026-11-10', title: 'Tech Drop', units: 1, letters: ['B'] },
        ]
        return new Response(JSON.stringify({ sources }), { status: 200 })
      }
      if (url === '/api/shelves') return new Response(JSON.stringify({ layout: shopLayout }), { status: 200 })
      if (url === '/api/shows/3/shelves') return new Response(JSON.stringify({ shelves: [], canCopy: false, layout, hasWins: false, typedSpots: [] }), { status: 200 })
      if (url === '/api/products') return new Response(JSON.stringify({ products }), { status: 200 })
      if (url === '/api/shows/3') return new Response(JSON.stringify({ show: showRow, stats: {} }), { status: 200 })
      return new Response('{}', { status: 404 })
    }),
  )
  mountShelves('/app/shows/3?tab=shelves')
  fireEvent.click(await screen.findByRole('button', { name: 'Copy units…' }))
  const dialog = await screen.findByRole('dialog', { name: 'Copy shelving units' })
  // The shop's units come ticked; A is taken here, so it will be D; C keeps its letter.
  expect(await within(dialog).findByText('2 shelves · 3 spots')).toBeInTheDocument()
  expect(within(dialog).getByTestId('copy-preview')).toHaveTextContent('A → DC → C')
  fireEvent.click(within(dialog).getByRole('radio', { name: 'Shelves only, spots empty' }))
  fireEvent.click(within(dialog).getByRole('button', { name: 'Copy 2 units' }))
  expect(await screen.findByText('Copied 2 units: A → D, C.')).toBeInTheDocument()
  expect(posts).toEqual([{ from: 'shop', to: 3, letters: ['A', 'C'], products: false }])
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(screen.getByRole('region', { name: 'Unit D' })).toBeInTheDocument()
})

test('a failed shelves read offers nothing that would save over the saved layout', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => (url.endsWith('/shelves') ? new Response(JSON.stringify({ error: 'Something went wrong.' }), { status: 500 }) : new Response('{}', { status: 404 }))),
  )
  mountShelves('/app/shows/3?tab=shelves')
  expect(await screen.findByText('Something went wrong.')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Add unit' })).toBeNull()
  expect(screen.queryByRole('button', { name: 'Save shelves' })).toBeNull()
})

/** The show page for a show that says how it sells; the server remembers each choice. */
function mountShow(show: Partial<Show>, opts: { can?: (p: string) => boolean; usual?: SaleMode; path?: string; laptopNeeded?: boolean } = {}) {
  const usual = opts.usual ?? 'winners_pick'
  const posts: unknown[] = []
  let current = { id: 3, key: 'k', date: '2026-11-12', startedAt: '2026-11-13T05:29:00Z', updatedAt: '2026-11-13T06:29:00Z', sourceUrl: null, messageCount: 9, title: null, recorded: true, ...show }
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/auth/csrf') return new Response(JSON.stringify({ token: 't' }), { status: 200 })
      if (url === '/api/shows/3/mode' && init?.method === 'POST') {
        const body = JSON.parse(String(init.body)) as { mode: SaleMode | null }
        posts.push(body)
        current = { ...current, saleMode: body.mode ?? usual, saleModeSet: body.mode !== null }
        return new Response(JSON.stringify({ show: current }), { status: 200 })
      }
      if (url === '/api/shows/3') return new Response(JSON.stringify({ show: current, stats: {}, laptopNeeded: opts.laptopNeeded }), { status: 200 })
      if (url.endsWith('/shelves')) return new Response(JSON.stringify({ shelves: [] }), { status: 200 })
      if (url.endsWith('/sales')) return new Response(JSON.stringify({ sales: [] }), { status: 200 })
      return new Response('{}', { status: 404 })
    }),
  )
  const who: AuthState = { ...auth, me: { ...auth.me!, organization: { ...auth.me!.organization, saleMode: usual } }, can: opts.can ?? (() => true) }
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={who}>
        <MemoryRouter initialEntries={[opts.path ?? '/app/shows/3']}>
          <Routes>
            <Route path="/app/shows/:id" element={<ShowDetail />} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  return posts
}

test('a manager chooses how one show sells, and can send it back to the shop’s usual way', async () => {
  const posts = mountShow({ saleMode: 'winners_pick', saleModeSet: false })
  const select = await screen.findByRole('combobox', { name: 'Sold as' })
  expect(select).toHaveValue('usual')
  expect(within(select).getByRole('option', { name: 'The shop’s usual way: Winners pick in chat' })).toBeInTheDocument()
  expect(screen.getByTestId('show-mode')).toHaveTextContent('The winner types a shelf spot in chat, like A5')
  expect(screen.getByRole('tab', { name: 'Shelves' })).toBeInTheDocument()

  fireEvent.change(select, { target: { value: 'listing' } })
  await waitFor(() => expect(posts).toEqual([{ mode: 'listing' }]))
  await waitFor(() => expect(screen.getByRole('combobox', { name: 'Sold as' })).toHaveValue('listing'))
  expect(screen.getByTestId('show-mode')).toHaveTextContent('Each listing is one product.')
  // Shelf spots are how a winner picks in chat: this show has none.
  expect(screen.queryByRole('tab', { name: 'Shelves' })).toBeNull()

  fireEvent.change(screen.getByRole('combobox', { name: 'Sold as' }), { target: { value: 'usual' } })
  await waitFor(() => expect(posts).toEqual([{ mode: 'listing' }, { mode: null }]))
  await waitFor(() => expect(screen.getByRole('combobox', { name: 'Sold as' })).toHaveValue('usual'))
  expect(screen.getByRole('tab', { name: 'Shelves' })).toBeInTheDocument()
})

test('someone who cannot change it reads how the show sells', async () => {
  mountShow({ saleMode: 'listing', saleModeSet: true }, { can: (p) => p === 'shows.view' })
  expect(await screen.findByTestId('show-mode')).toHaveTextContent('Sold as: One product per listing')
  expect(screen.getByTestId('show-mode')).not.toHaveTextContent('usual way')
  expect(screen.queryByRole('combobox', { name: 'Sold as' })).toBeNull()
})

test('a show that follows the shop says so', async () => {
  mountShow({ saleMode: 'listing', saleModeSet: false }, { can: (p) => p === 'shows.view', usual: 'listing' })
  expect(await screen.findByTestId('show-mode')).toHaveTextContent('Sold as: One product per listing (the shop’s usual way)')
})

test('a link to the Shelves tab of a one-product show lands on Sales', async () => {
  mountShow({ saleMode: 'listing', saleModeSet: true }, { path: '/app/shows/3?tab=shelves' })
  await screen.findByTestId('show-mode')
  expect(screen.queryByTestId('shelves')).toBeNull()
  expect(screen.getByRole('tab', { name: 'Sales' })).toHaveAttribute('aria-selected', 'true')
})

test('a laptop whose clock is out is named on the show page, with what to put right', async () => {
  const show = { id: 3, key: 'k', date: '2026-11-12', startedAt: '2026-11-13T05:29:00Z', updatedAt: '2026-11-13T06:29:00Z', sourceUrl: null, messageCount: 9, title: null, recorded: true }
  const clockProblems = [
    { laptop: 'Front laptop', seconds: 62 },
    { laptop: 'Back laptop', seconds: -40 },
    { laptop: null, seconds: null },
  ]
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url === '/api/shows/3') return new Response(JSON.stringify({ show, stats: {}, clockProblems }), { status: 200 })
      if (url.endsWith('/sales')) return new Response(JSON.stringify({ sales: [] }), { status: 200 })
      return new Response('{}', { status: 404 })
    }),
  )
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthContext.Provider value={auth}>
        <MemoryRouter initialEntries={['/app/shows/3']}>
          <Routes>
            <Route path="/app/shows/:id" element={<ShowDetail />} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  const warning = await screen.findByTestId('clock-warning')
  expect(warning).toHaveTextContent('Winners’ picks are not suggested for this show.')
  expect(warning).toHaveTextContent('The clock on Front laptop is about 62 seconds fast.')
  expect(warning).toHaveTextContent('The clock on Back laptop is about 40 seconds slow.')
  expect(warning).toHaveTextContent('The clock on a laptop was not steady during the show')
  expect(warning).toHaveTextContent('Set that laptop to set its date and time automatically')
})

test('a show whose laptops keep good time says nothing about clocks', async () => {
  mountShow({ saleMode: 'winners_pick', saleModeSet: false })
  await screen.findByTestId('show-mode')
  expect(screen.queryByTestId('clock-warning')).toBeNull()
})

test('a show that needs no laptop says so; one that does says nothing', async () => {
  mountShow({ saleMode: 'listing', saleModeSet: false }, { usual: 'listing', laptopNeeded: false })
  expect(await screen.findByTestId('no-laptop')).toHaveTextContent('No laptop is needed for this show')
})

test('a show that needs its laptop has no such note', async () => {
  mountShow({ saleMode: 'winners_pick', saleModeSet: false }, { laptopNeeded: true })
  await screen.findByTestId('show-mode')
  expect(screen.queryByTestId('no-laptop')).toBeNull()
})

test('a live show whose laptop went quiet says so on the show page', async () => {
  const show = { id: 3, key: 'k', date: '2026-11-12', startedAt: '2026-11-13T05:29:00Z', updatedAt: '2026-11-13T06:29:00Z', sourceUrl: null, messageCount: 9, title: null, recorded: true }
  const liveGaps = [{ showId: 3, title: 'Friday night', code: 'no_chat', minutes: 9 }]
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url === '/api/shows/3') return new Response(JSON.stringify({ show, stats: {}, liveGaps }), { status: 200 })
      if (url.endsWith('/sales')) return new Response(JSON.stringify({ sales: [] }), { status: 200 })
      return new Response('{}', { status: 404 })
    }),
  )
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthContext.Provider value={auth}>
        <MemoryRouter initialEntries={['/app/shows/3']}>
          <Routes>
            <Route path="/app/shows/:id" element={<ShowDetail />} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  const card = await screen.findByTestId('live-gaps')
  expect(card).toHaveTextContent('No chat has come in from the laptop for 9 minutes.')
  expect(screen.queryByRole('link', { name: 'Open the show' })).toBeNull()
})

// ---------- naming a win's product from the show's sales, beside its chat ----------

const reviewer = { ...auth, can: (p: string) => ['shows.view', 'review.act'].includes(p) }
const glow: Product = {
  id: 1,
  name: 'Glow serum',
  notes: null,
  active: true,
  skus: [{ id: 7, productId: 1, code: 'GLOW', name: '', priceCents: 100, weightOz: null, onHand: 9, reserved: 0, available: 9, short: 0, lowStockAt: 0, low: false, active: true, aliases: [] }],
}
// A win still waiting for its product (made-up buyer), with what the winner said after it.
const waiting = (over: Partial<Sale> = {}): Sale =>
  sale({
    id: 5,
    buyer: 'pat_pulls',
    sku: null,
    item: 'CHOOSE ANY PRODUCT #12',
    status: 'detected',
    review: { id: 77, reason: 'unmatched_item' },
    toPick: true,
    notOurs: false,
    chat: [{ seq: 31, username: 'pat_pulls', body: 'A5 please', capturedAt: '2026-10-25T01:38:20Z', role: 'buyer', after: true, namesLot: false }],
    ...over,
  })

function mountAs(who: AuthState, sales: Sale[], after: Sale[] = sales) {
  const posts: { url: string; body: unknown }[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === 'POST') {
        posts.push({ url, body: JSON.parse(String(init.body)) })
        return new Response(JSON.stringify({ alsoResolved: 0 }), { status: 200 })
      }
      if (url === '/api/auth/csrf') return new Response(JSON.stringify({ token: 't' }), { status: 200 })
      if (url === '/api/products') return new Response(JSON.stringify({ products: [glow] }), { status: 200 })
      if (url.endsWith('/sales')) return new Response(JSON.stringify({ sales: posts.length ? after : sales }), { status: 200 })
      return new Response('{}', { status: 404 })
    }),
  )
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthContext.Provider value={who}>
        <MemoryRouter initialEntries={['/app/shows/3']}>
          <Routes>
            <Route path="/app/shows/:id" element={<ShowDetail />} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  return posts
}

test("a win waiting for its product is named from the show page, with the winner's chat in the dialog", async () => {
  const named = waiting({ sku: { id: 7, code: 'GLOW', name: '', productName: 'Glow serum' }, status: 'paid', review: null })
  const posts = mountAs(reviewer, [waiting()], [named])
  const button = await screen.findByTestId('name-product-5')
  expect(button).toHaveTextContent('needs a decision · choose product')
  fireEvent.click(button)

  // The chat stays in view while choosing: the winner's own line is marked.
  const said = await screen.findByTestId('picker-chat-5')
  expect(said.querySelector('.chat-line.hit')).toHaveTextContent('A5 please')
  // One win at a time here: no "also use it for the other lots".
  expect(screen.queryByTestId('apply-similar')).toBeNull()

  const box = screen.getByRole('combobox')
  fireEvent.focus(box)
  fireEvent.change(box, { target: { value: 'glow' } })
  await waitFor(() => expect(screen.getAllByRole('option')).toHaveLength(1))
  fireEvent.click(screen.getByRole('option'))
  fireEvent.click(screen.getByTestId('use-product'))

  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0]!.url).toBe('/api/review/77/resolve')
  expect(posts[0]!.body).toMatchObject({ action: 'assign_sku', skuId: 7, applyToSimilar: false })
  expect(await screen.findByTestId('product-named')).toHaveTextContent("Glow serum set for pat_pulls's")
  expect(screen.queryByTestId('picker-chat-5')).toBeNull()
  expect(screen.queryByTestId('name-product-5')).toBeNull()
})

test("the open chat of a waiting win offers to choose its product too", async () => {
  mountAs(reviewer, [waiting()])
  fireEvent.click(await screen.findByTestId('chat-toggle-5'))
  expect(screen.getByTestId('sale-chat-5')).not.toHaveTextContent('nothing here changes the sale')
  fireEvent.click(screen.getByTestId('name-from-chat-5'))
  expect(await screen.findByTestId('picker-chat-5')).toBeInTheDocument()
})

test('only a win whose open question is which product it is gets the button', async () => {
  mountAs(reviewer, [
    // Settled with no product: not one of ours, its question ignored.
    waiting({ id: 6, buyer: 'nora', review: null, notOurs: true }),
    // The stream saw the card declined: a question for Review, not a product to choose.
    waiting({ id: 8, buyer: 'omar', review: { id: 80, reason: 'decline_seen' } }),
    // A sale with a product, paid.
    sale({ id: 9, buyer: 'quin', status: 'paid' }),
  ])
  const nora = await screen.findByTestId('sale-6')
  expect(nora).toHaveTextContent('Paid on Whatnot · not one of our products')
  expect(screen.queryByTestId('name-product-6')).toBeNull()
  expect(screen.queryByTestId('name-product-8')).toBeNull()
  expect(screen.getByTestId('open-review-8')).toHaveAttribute('href', '/app/review/3')
  expect(screen.queryByTestId('name-product-9')).toBeNull()
  // A settled win is not counted as needing a decision.
  expect(screen.getByRole('button', { name: /Needs a decision/ })).toHaveTextContent('1')
})

test('someone who cannot settle Review questions reads the status, with no button', async () => {
  mountAs(auth, [waiting()])
  expect(await screen.findByTestId('sale-5')).toHaveTextContent('needs a decision')
  expect(screen.queryByTestId('name-product-5')).toBeNull()
  fireEvent.click(screen.getByTestId('chat-toggle-5'))
  expect(screen.queryByTestId('name-from-chat-5')).toBeNull()
})
