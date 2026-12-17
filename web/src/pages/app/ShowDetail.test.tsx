import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router'
import { AuthContext, type AuthState } from '../../auth/context'
import type { ChatMessage, Product, Sale, SaleMode, Show } from '../../lib/api'
import { CHAT_PAGE, CHAT_SEARCH_MS, ShowDetail } from './ShowDetail'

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

const BLIND = { id: 8, productId: 2, code: 'BB-01', name: '', priceCents: 500, weightOz: null, onHand: 5, reserved: 0, available: 5, short: 0, lowStockAt: 0, low: false, active: true, aliases: [] }

function mount(sales: Sale[], permissions?: string[]) {
  if (permissions) auth.me!.permissions = permissions
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/sales')) return new Response(JSON.stringify({ sales }), { status: 200 })
    if (url === '/api/products') return new Response(JSON.stringify({ products: [{ id: 2, name: 'Beauty Blind Bag', notes: null, active: true, skus: [BLIND] }] }), { status: 200 })
    if (url === '/api/auth/csrf') return new Response(JSON.stringify({ token: 't' }), { status: 200 })
    if (init?.method === 'PATCH') return new Response(JSON.stringify({ picked: false }), { status: 200 })
    return new Response('{}', { status: 404 })
  })
  vi.stubGlobal('fetch', fetchMock)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return {
    fetchMock,
    ...render(
      <QueryClientProvider client={qc}>
        <AuthContext.Provider value={auth}>
          <MemoryRouter initialEntries={['/app/shows/3']}>
            <Routes>
              <Route path="/app/shows/:id" element={<ShowDetail />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    ),
  }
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

test('a sale whose product was named still says which auction it was won on', async () => {
  mount([sale({ item: '$1 BEAUTY PULLS #520' }), sale({ id: 2, buyer: 'kat.c', seq: 40 })])
  expect(await screen.findByTestId('won-auction-1')).toHaveTextContent('Won: $1 BEAUTY PULLS #520')
  // A product named just like its listing is not said twice.
  expect(screen.queryByTestId('won-auction-2')).toBeNull()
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
        // (The picks the tab marks are read once, apart: not a search.)
        if (!url.includes('/messages') || url.includes('/messages/picks')) return Promise.resolve(new Response('{}', { status: 404 }))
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

test('the line where a winner picked a product is marked in soft green, and the others are not', async () => {
  const line = (id: number, username: string, body: string): ChatMessage => ({ id, seq: id, username, body, rawText: `${username} ${body}`, capturedAt: '2026-10-25T01:38:05Z' })
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url.endsWith('/messages/picks')) return new Response(JSON.stringify({ messageIds: [12] }), { status: 200 })
      if (url.includes('/messages')) return new Response(JSON.stringify({ total: 2, messages: [line(11, 'kat.c', 'A2 or B4'), line(12, 'lani808', 'b4 please')] }), { status: 200 })
      return new Response('{}', { status: 404 })
    }),
  )
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthContext.Provider value={auth}>
        <MemoryRouter initialEntries={['/app/shows/3?tab=messages']}>
          <Routes>
            <Route path="/app/shows/:id" element={<ShowDetail />} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  const picked = await screen.findByTestId('picked-12')
  expect(picked).toHaveClass('chat-line', 'picked')
  expect(picked).toHaveTextContent('b4 please')
  expect(screen.getByText('A2 or B4').closest('.chat-line')).not.toHaveClass('picked')
  expect(screen.getByTestId('picked-key')).toHaveTextContent('a buyer picked a shelf spot')
})

test('"I pick A24" is light green even with no shelves laid out; the platform and two spots are not', async () => {
  const line = (id: number, username: string, body: string): ChatMessage => ({ id, seq: id, username, body, rawText: `${username} ${body}`, capturedAt: '2026-10-25T01:38:05Z' })
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url.endsWith('/messages/picks')) return new Response(JSON.stringify({ messageIds: [] }), { status: 200 })
      if (url.includes('/messages')) return new Response(JSON.stringify({ total: 3, messages: [line(21, 'kat.c', 'I pick A24'), line(22, '', 'kat.c won A24'), line(23, 'lani808', 'A2 or B4')] }), { status: 200 })
      return new Response('{}', { status: 404 })
    }),
  )
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthContext.Provider value={auth}>
        <MemoryRouter initialEntries={['/app/shows/3?tab=messages']}>
          <Routes>
            <Route path="/app/shows/:id" element={<ShowDetail />} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  expect(await screen.findByTestId('picked-21')).toHaveClass('chat-line', 'picked')
  expect(screen.getByText('kat.c won A24').closest('.chat-line')).not.toHaveClass('picked')
  expect(screen.getByText('A2 or B4').closest('.chat-line')).not.toHaveClass('picked')
})

test('every line of a long show can be read: the next page loads on request, the newest last', async () => {
  const total = CHAT_PAGE + 3
  const line = (id: number): ChatMessage => ({ id, seq: id, username: 'u', body: `line ${id}`, rawText: `u line ${id}`, capturedAt: '2026-10-25T01:38:05Z' })
  const asked: string[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url.endsWith('/messages/picks')) return new Response(JSON.stringify({ messageIds: [] }), { status: 200 })
      if (!url.includes('/messages')) return new Response('{}', { status: 404 })
      const p = new URL(url, 'http://ops.test').searchParams
      asked.push(p.get('offset') ?? '')
      const offset = Number(p.get('offset')), limit = Number(p.get('limit'))
      const ids = Array.from({ length: Math.max(0, Math.min(limit, total - offset)) }, (_, i) => offset + i + 1)
      return new Response(JSON.stringify({ total, messages: ids.map(line) }), { status: 200 })
    }),
  )
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthContext.Provider value={auth}>
        <MemoryRouter initialEntries={['/app/shows/3?tab=messages']}>
          <Routes>
            <Route path="/app/shows/:id" element={<ShowDetail />} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  expect(await screen.findByText(`line ${CHAT_PAGE}`)).toBeInTheDocument()
  expect(screen.queryByText(`line ${total}`)).toBeNull()
  expect(screen.getByTestId('messages-more')).toHaveTextContent(`Showing ${CHAT_PAGE} of ${total}.`)
  fireEvent.click(screen.getByTestId('messages-more-button'))
  expect(await screen.findByText(`line ${total}`)).toBeInTheDocument()
  expect(asked).toEqual(['0', String(CHAT_PAGE)])
  expect(screen.queryByTestId('messages-more')).toBeNull()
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

test("a show with no shelves says so and points to the shop's Shelves page", async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url === '/api/shows/3') return new Response(JSON.stringify({ show: showRow, stats: {}, noShelves: true }), { status: 200 })
      return new Response('{}', { status: 404 })
    }),
  )
  mountShelves('/app/shows/3')
  // The header reads in the shop's zone, like every other time on the page (live show, 2026-11-13).
  expect(await screen.findByText(/^Started 11:29\sPM/)).toBeInTheDocument()
  const note = await screen.findByTestId('no-shelves')
  expect(note).toHaveTextContent('This show has no shelves laid out.')
  // Nobody lays out one show apart from the shop: the note leads to the Shelves page, no tab.
  expect(within(note).getByRole('link', { name: 'Lay out the shelves' })).toHaveAttribute('href', '/app/shelves')
  expect(screen.queryByRole('tab', { name: 'Shelves' })).toBeNull()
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

  fireEvent.change(select, { target: { value: 'listing' } })
  await waitFor(() => expect(posts).toEqual([{ mode: 'listing' }]))
  await waitFor(() => expect(screen.getByRole('combobox', { name: 'Sold as' })).toHaveValue('listing'))
  expect(screen.getByTestId('show-mode')).toHaveTextContent('Each listing is one product.')

  fireEvent.change(screen.getByRole('combobox', { name: 'Sold as' }), { target: { value: 'usual' } })
  await waitFor(() => expect(posts).toEqual([{ mode: 'listing' }, { mode: null }]))
  await waitFor(() => expect(screen.getByRole('combobox', { name: 'Sold as' })).toHaveValue('usual'))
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

test("an old link to a show's Shelves tab lands on Sales", async () => {
  mountShow({ saleMode: 'winners_pick', saleModeSet: true }, { path: '/app/shows/3?tab=shelves' })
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

const MANAGER = ['shows.view', 'review.act']

test('a manager can change the product of a standing, named sale from the show page', async () => {
  const { fetchMock } = mount([sale({ orderId: 8, orderStatus: 'open' })], MANAGER)
  fireEvent.click(await screen.findByTestId('change-product-1'))
  expect(await screen.findByTestId('change-product-save')).toHaveTextContent('Change the product')
  const box = screen.getByRole('combobox', { name: /New product for jess_pulls/ })
  fireEvent.focus(box)
  fireEvent.change(box, { target: { value: 'blind' } })
  fireEvent.click(await screen.findByRole('option', { name: /Blind Bag/ }))
  const salesReads = () => fetchMock.mock.calls.filter(([u]) => String(u).endsWith('/sales')).length
  const before = salesReads()
  fireEvent.click(screen.getByTestId('change-product-save'))
  await waitFor(() => {
    const patch = fetchMock.mock.calls.find(([u, init]) => init?.method === 'PATCH' && /\/api\/orders\/sales\/1\/product$/.test(String(u)))
    expect(patch && JSON.parse(String(patch[1]!.body))).toEqual({ skuId: 8 })
  })
  // the list is read again and the same message as on Orders is shown
  expect(await screen.findByTestId('product-named')).toHaveTextContent("jess_pulls's line 29 is now Beauty Blind Bag. The Holo slab is back in stock.")
  expect(salesReads()).toBeGreaterThan(before)
  expect(screen.queryByTestId('change-product-save')).toBeNull()
})

test('a sale with two products offers one change per product, and one more can be added', async () => {
  const bag = { id: 8, code: 'BB-01', name: '', productName: 'Beauty Blind Bag' }
  mount([sale({ orderId: 8, orderStatus: 'paid', status: 'paid', products: [{ rowId: 61, quantity: 1, shareCents: 750, sku: { id: 4, code: 'HOLO', name: '', productName: 'Holo slab' } }, { rowId: 62, quantity: 1, shareCents: 750, sku: bag }] })], MANAGER)
  const group = await screen.findByTestId('sale-1')
  expect(within(group).getByRole('button', { name: 'Change Holo slab' })).toBeInTheDocument()
  expect(within(group).getByRole('button', { name: 'Change Beauty Blind Bag' })).toBeInTheDocument()
  fireEvent.click(within(group).getByTestId('add-product-1'))
  expect(await screen.findByTestId('change-product-save')).toHaveTextContent('Add the product')
})

test('no change action without review.act, for a shipped order, a cancelled sale or a sale with no product', async () => {
  const rows = [
    sale({ id: 1, orderId: 8, orderStatus: 'open' }),
    sale({ id: 2, buyer: 'shipped_sam', orderId: 9, orderStatus: 'shipped' }),
    sale({ id: 3, buyer: 'cancel_cat', orderId: 10, orderStatus: 'open', status: 'cancelled' }),
    sale({ id: 4, buyer: 'nameless_ned', orderId: 11, orderStatus: 'open', sku: null, status: 'detected' }),
  ]
  const { unmount } = mount(rows, ['shows.view'])
  await screen.findByTestId('sale-1')
  expect(screen.queryByTestId('change-product-1')).toBeNull()
  unmount()
  mount(rows, MANAGER)
  expect(await screen.findByTestId('change-product-1')).toBeInTheDocument()
  for (const id of [2, 3, 4]) {
    expect(screen.queryByTestId(`change-product-${id}`)).toBeNull()
    expect(screen.queryByTestId(`add-product-${id}`)).toBeNull()
  }
})

test('a recording of a show on another Whatnot account says so in words', async () => {
  const show = { id: 3, key: 'k', date: '2026-11-12', startedAt: '2026-11-13T05:29:00Z', updatedAt: '2026-11-13T06:29:00Z', sourceUrl: null, messageCount: 9, title: null, recorded: true }
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url === '/api/shows/3') return new Response(JSON.stringify({ show, stats: {}, otherAccount: { username: 'shop_made_up' } }), { status: 200 })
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
  const note = await screen.findByTestId('other-account')
  expect(note).toHaveTextContent('another Whatnot account than @shop_made_up')
})
