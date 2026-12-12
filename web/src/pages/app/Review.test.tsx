import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router'
import type { Product, ReviewItem, Sale, Sku } from '../../lib/api'
import { Review } from './Review'

const item: ReviewItem = {
  id: 7,
  showId: 3,
  showDate: '2026-10-24',
  reason: 'unmatched_item',
  summary: 'kat.c won "mystery box" for $12.00: no product by that name.',
  source: 'rules',
  status: 'open',
  proposal: null,
  message: null,
  context: [],
  sale: null,
  createdAt: '2026-10-25T01:38:06Z',
}
const sku = (id: number, productId: number, code: string, name: string, aliases: string[] = []): Sku => ({
  id,
  productId,
  code,
  name,
  priceCents: null,
  weightOz: null,
  onHand: 3,
  reserved: 0,
  available: 3,
  short: 0,
  lowStockAt: 0,
  low: false,
  active: true,
  aliases: aliases.map((alias, i) => ({ id: i + 1, alias })),
})
const products: Product[] = [
  { id: 1, name: 'Red bundle', notes: null, active: true, skus: [sku(1, 1, 'RED', ''), sku(3, 1, 'RED-XL', 'XL')] },
  { id: 2, name: 'Holo slab', notes: null, active: true, skus: [sku(4, 2, 'HOLO', 'Charizard', ['charizard slab'])] },
]

function mount(items: ReviewItem[], path: string, extra: Record<string, unknown> = {}, perShow: Record<string, unknown> = {}) {
  const posts: { url: string; body: unknown }[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/review') return new Response(JSON.stringify({ items, ...extra }), { status: 200 })
      if (url.startsWith('/api/review?showId=')) return new Response(JSON.stringify(perShow), { status: 200 })
      if (url === '/api/products') return new Response(JSON.stringify({ products }), { status: 200 })
      if (url === '/api/auth/csrf') return new Response(JSON.stringify({ token: 't' }), { status: 200 })
      if (init?.method === 'POST') {
        posts.push({ url, body: JSON.parse(String(init.body)) })
        return new Response('{}', { status: 200 })
      }
      return new Response('{}', { status: 404 })
    }),
  )
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/app/review" element={<Review />} />
          <Route path="/app/review/:showId" element={<Review />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return posts
}

test('the queue is listed by show, newest first, and a show opens only its own decisions', async () => {
  mount(
    [
      item,
      { ...item, id: 8, showId: 5, showDate: '2026-10-25', reason: 'low_confidence', summary: 'viewer_vic: "I will take it" — a sale?' },
      { ...item, id: 9, reason: 'possible_duplicate', summary: 'Same win twice?' },
    ],
    '/app/review',
  )
  const rows = await screen.findAllByTestId(/^review-show-/)
  expect(rows).toHaveLength(2)
  expect(rows[0]).toHaveTextContent(/Oct 25.*show/)
  expect(rows[0]).toHaveTextContent('Not sure (1)')
  expect(rows[0]).toHaveTextContent('1 decision')
  expect(rows[1]).toHaveTextContent(/Oct 24.*show/)
  expect(rows[1]).toHaveTextContent('Item not recognised (1) · Same win twice? (1)')
  expect(rows[1]).toHaveTextContent('2 decisions')
  expect(screen.queryByTestId('review-7')).toBeNull()

  fireEvent.click(rows[1])
  expect(await screen.findByTestId('review-7')).toBeInTheDocument()
  expect(screen.getByTestId('review-9')).toBeInTheDocument()
  expect(screen.queryByTestId('review-8')).toBeNull()
  expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent(/Oct 24.*show/)
  expect(screen.getByRole('link', { name: 'Open the show' })).toHaveAttribute('href', '/app/shows/3')
  fireEvent.click(screen.getByRole('link', { name: '← All shows' }))
  expect(await screen.findAllByTestId(/^review-show-/)).toHaveLength(2)
})

test('more decisions than the page lists: the true count is said, and every show is listed with its own count', async () => {
  // The page holds only the oldest show's decisions; the server counts the newest show too.
  const shows = [
    { showId: 5, showDate: '2026-11-13', count: 3, byReason: { price_mismatch: 3 } },
    { showId: 3, showDate: '2026-10-25', count: 204, byReason: { unmatched_item: 204 } },
  ]
  mount([item, { ...item, id: 9 }], '/app/review', { total: 207, more: true, shows })
  expect(await screen.findByText(/207 decisions waiting across 2 shows/)).toBeInTheDocument()
  expect(screen.getByTestId('review-more')).toBeInTheDocument()
  expect(screen.getByTestId('review-show-5')).toHaveTextContent('Price differs from the payment file (3)')
  expect(screen.getByTestId('review-show-5')).toHaveTextContent('3 decisions')
  expect(screen.getByTestId('review-show-3')).toHaveTextContent('204 decisions')
})

test('a show past the page opens on its own decisions, asked for by show', async () => {
  const newer = { ...item, id: 31, showId: 5, showDate: '2026-11-13', reason: 'price_mismatch' }
  mount([item], '/app/review/5', { total: 207, more: true, shows: [] }, { items: [newer], total: 1, more: false })
  expect(await screen.findByTestId('review-31')).toBeInTheDocument()
  expect(screen.queryByTestId('review-hidden')).toBeNull()
})

test('a show with more decisions than a page says how many are not listed yet', async () => {
  mount([item], '/app/review/3', { total: 400, more: true, shows: [] }, { items: [item], total: 250, more: true })
  expect(await screen.findByTestId('review-hidden')).toHaveTextContent('249 more decisions are waiting in this show')
})

test('a show whose queue is clear says so and points at the other shows', async () => {
  mount([{ ...item, id: 8, showId: 5, showDate: '2026-10-25' }], '/app/review/3')
  expect(await screen.findByText('Nothing waiting', { exact: true })).toBeInTheDocument()
  expect(screen.getByRole('link', { name: '1 decision is waiting in other shows.' })).toHaveAttribute('href', '/app/review')
})

test('an unrecognised item is matched to a SKU by searching the catalogue, then assigned', async () => {
  const posts = mount([item], '/app/review/3')
  const box = await screen.findByRole('combobox', { name: 'SKU for review 7' })
  const use = screen.getByRole('button', { name: 'Use this SKU' })
  expect(use).toBeDisabled()
  fireEvent.focus(box)
  fireEvent.change(box, { target: { value: 'chari' } })
  await waitFor(() => expect(screen.getAllByRole('option')).toHaveLength(1))
  expect(screen.getByRole('option')).toHaveTextContent('Holo slab Charizard')
  expect(screen.getByRole('option')).toHaveTextContent('HOLO · 3 available')
  fireEvent.click(screen.getByRole('option'))
  expect(box).toHaveValue('Holo slab · Charizard (HOLO)')
  expect(use).toBeEnabled()
  fireEvent.click(use)
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0]).toEqual({ url: '/api/review/7/resolve', body: { action: 'assign_sku', skuId: 4, remember: true } })
})

test('a title that names one lot of one show is not offered to be remembered', async () => {
  // Only the fields the card reads: the server says the name cannot be learned.
  const lot = { id: 40, item: '$1 BEAUTY PULLS #520', itemTitle: '$1 BEAUTY PULLS', lot: 520, rememberName: false } as Sale
  const posts = mount([{ ...item, summary: 'buyer_one bought "$1 BEAUTY PULLS #520" — which product is that?', sale: lot }], '/app/review/3')
  const box = await screen.findByRole('combobox', { name: 'SKU for review 7' })
  expect(screen.queryByRole('checkbox', { name: /remember this name/ })).toBeNull()
  fireEvent.focus(box)
  fireEvent.change(box, { target: { value: 'chari' } })
  await waitFor(() => expect(screen.getAllByRole('option')).toHaveLength(1))
  fireEvent.click(screen.getByRole('option'))
  fireEvent.click(screen.getByRole('button', { name: 'Use this SKU' }))
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0]!.body).toEqual({ action: 'assign_sku', skuId: 4, remember: false })
})

test('a title that names a product is still offered, ticked', async () => {
  const named = { id: 41, item: 'Mystery Pull Bag', itemTitle: 'Mystery Pull Bag', lot: null, rememberName: true } as Sale
  mount([{ ...item, sale: named }], '/app/review/3')
  await screen.findByRole('combobox', { name: 'SKU for review 7' })
  expect(screen.getByRole('checkbox', { name: /remember this name/ })).toBeChecked()
})

test('in a winner’s-pick show the box is offered but not ticked: the product is that winner’s pick', async () => {
  const named = { id: 42, item: 'Mystery Pull Bag', itemTitle: 'Mystery Pull Bag', lot: null, rememberName: true, saleMode: 'winners_pick' } as Sale
  const posts = mount([{ ...item, sale: named }], '/app/review/3')
  const box = await screen.findByRole('combobox', { name: 'SKU for review 7' })
  const remember = screen.getByRole('checkbox', { name: /remember this name/ })
  expect(remember).not.toBeChecked()
  // A person may still say this lot is always that product.
  fireEvent.click(remember)
  fireEvent.focus(box)
  fireEvent.change(box, { target: { value: 'chari' } })
  await waitFor(() => expect(screen.getAllByRole('option')).toHaveLength(1))
  fireEvent.click(screen.getByRole('option'))
  fireEvent.click(screen.getByRole('button', { name: 'Use this SKU' }))
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0]!.body).toEqual({ action: 'assign_sku', skuId: 4, remember: true })
})

test('a winner who typed a shelf spot gets that product suggested, not remembered as a name', async () => {
  const posts = mount([{ ...item, shelf: { spot: 'B4', skuId: 4, name: 'Holo slab Charizard' } }], '/app/review/3')
  expect(await screen.findByTestId('shelf-pick')).toHaveTextContent('Typed B4 in chat: Holo slab Charizard')
  expect(screen.getByRole('checkbox', { name: /remember this name/ })).not.toBeChecked()
  fireEvent.click(screen.getByRole('button', { name: 'Use this SKU' }))
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0]!.body).toEqual({ action: 'assign_sku', skuId: 4, remember: false })
})

test('a product in several colours waits for a person to pick the colour when the winner named none', async () => {
  const colours = [
    { skuId: 4, colour: 'Black', name: 'Wireless headphone Black', product: 'Wireless headphone' },
    { skuId: 5, colour: 'Pink', name: 'Wireless headphone Pink', product: 'Wireless headphone' },
  ]
  const posts = mount([{ ...item, shelf: { spot: 'D2', skuId: 4, name: 'Wireless headphone', colours, colourOpen: true } }], '/app/review/3')
  expect(await screen.findByTestId('shelf-pick')).toHaveTextContent('Typed D2 in chat: Wireless headphone on this show’s shelves. The winner did not say which colour: pick one.')
  // The black ones the spot holds are not chosen for the winner.
  expect(screen.getByRole('button', { name: 'Use this SKU' })).toBeDisabled()
  const pink = screen.getByRole('button', { name: 'Pink' })
  expect(pink).toHaveAttribute('aria-pressed', 'false')
  fireEvent.click(pink)
  expect(pink).toHaveAttribute('aria-pressed', 'true')
  fireEvent.click(screen.getByRole('button', { name: 'Use this SKU' }))
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0]!.body).toEqual({ action: 'assign_sku', skuId: 5, remember: false })
})

test('a colour the winner named is chosen and can still be changed', async () => {
  const colours = [
    { skuId: 4, colour: 'Black', name: 'Wireless headphone Black', product: 'Wireless headphone' },
    { skuId: 5, colour: 'Pink', name: 'Wireless headphone Pink', product: 'Wireless headphone' },
  ]
  const pick = { state: 'product', spot: 'D2', skuId: 5, name: 'Wireless headphone Pink', colours, held: ['off'] }
  mount([{ ...item, proposal: { action: 'assign_sku', skuId: 5, pick } }], '/app/review/3')
  expect(await screen.findByRole('button', { name: 'Pink' })).toHaveAttribute('aria-pressed', 'true')
  fireEvent.click(screen.getByRole('button', { name: 'Black' }))
  expect(screen.getByRole('button', { name: 'Black' })).toHaveAttribute('aria-pressed', 'true')
})

test('a refund Whatnot made is answered by cancelling the win or packing it anyway, never ignored', async () => {
  const standing = { id: 50, item: 'Red bundle', status: 'paid', sku: { id: 1, code: 'RED', name: '', productName: 'Red bundle' } } as Sale
  const refund = { ...item, reason: 'order_refunded', summary: "Whatnot refunded $12.00 on made_up_ann's win of Red bundle. Do not pack it until someone checks.", sale: standing }
  const posts = mount([refund], '/app/review/3')
  const card = await screen.findByTestId('review-7')
  expect(card).toHaveTextContent('Refunded on Whatnot: check before packing')
  expect(card).not.toHaveTextContent('order_refunded')
  expect(screen.queryByRole('button', { name: 'Ignore' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Cancel this win' }))
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0]).toEqual({ url: '/api/review/7/resolve', body: { action: 'set_status', status: 'cancelled' } })
  fireEvent.click(screen.getByRole('button', { name: 'Pack it anyway' }))
  await waitFor(() => expect(posts).toHaveLength(2))
  expect(posts[1]!.body).toEqual({ action: 'pack_anyway' })
})

test('a card the stream showed declined is flagged: leave it to Whatnot, or close the sale if sure', async () => {
  const standing = { id: 50, item: 'Red bundle', status: 'paid', sku: { id: 1, code: 'RED', name: '', productName: 'Red bundle' } } as Sale
  const flag = { ...item, reason: 'decline_seen', summary: "Whatnot showed made_up_ann's card declined for 1 × Red bundle ($25.00).", sale: standing }
  const posts = mount([flag, { ...item, id: 8, reason: 'order_declined', summary: "Whatnot declined made_up_bo's payment for 1 × Lot 4 ($11.00).", sale: null }], '/app/review/3')
  const card = await screen.findByTestId('review-7')
  expect(card).toHaveTextContent('Card declined: waiting for Whatnot')
  expect(card).not.toHaveTextContent('decline_seen')
  fireEvent.click(screen.getByRole('button', { name: 'Leave it to Whatnot' }))
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0]).toEqual({ url: '/api/review/7/resolve', body: { action: 'dismiss' } })
  fireEvent.click(screen.getByTestId('mark-declined'))
  await waitFor(() => expect(posts).toHaveLength(2))
  expect(posts[1]!.body).toEqual({ action: 'set_status', status: 'payment_failed' })
  // A payment Whatnot declined with no sale here: nothing to do but know of it.
  const other = screen.getByTestId('review-8')
  expect(other).toHaveTextContent('Payment declined: nothing recorded')
  expect(other.querySelectorAll('button')).toHaveLength(1)
  expect(other.querySelector('button')).toHaveTextContent('Got it')
})

test('one lot shown won by two buyers: cancel this sale, or leave it to Whatnot', async () => {
  const doubted = { id: 60, item: 'Red bundle #41', status: 'paid', sku: { id: 1, code: 'RED', name: '', productName: 'Red bundle' } } as Sale
  const posts = mount([{ ...item, reason: 'lot_won_twice', summary: 'Red bundle #41 was won by made_up_ann and then by made_up_bo.', sale: doubted }], '/app/review/3')
  const card = await screen.findByTestId('review-7')
  expect(card).toHaveTextContent('One lot, two winners')
  expect(card).not.toHaveTextContent('lot_won_twice')
  expect(screen.getByRole('button', { name: 'Leave it to Whatnot' })).toBeInTheDocument()
  fireEvent.click(screen.getByTestId('cancel-duplicate'))
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0]).toEqual({ url: '/api/review/7/resolve', body: { action: 'set_status', status: 'cancelled' } })
})

test('after the show, each waiting win says what its winner picked, in words', async () => {
  const win = (id: number, pick: Record<string, unknown>, action = 'none'): ReviewItem => ({ ...item, id, summary: `made_up_${id} bought "CHOOSE ANY PRODUCT YOU WANT #${id}" — which product is that?`, proposal: { action, pick, ...(pick.skuId ? { skuId: pick.skuId } : {}) } })
  const posts = mount(
    [
      win(11, { state: 'product', spot: 'B4', skuId: 4, name: 'Holo slab Charizard', held: ['off'] }, 'assign_sku'),
      win(12, { state: 'none' }),
      win(13, { state: 'unknown_code', spot: 'D7' }),
      win(14, { state: 'several', spots: ['B4', 'C3'] }),
      win(15, { state: 'product', spot: 'C3', skuId: 4, name: 'Holo slab Charizard', held: ['unconfirmed', 'clock'] }, 'assign_sku'),
    ],
    '/app/review/3',
  )
  const picked = await screen.findByTestId('review-11')
  expect(picked).toHaveTextContent('Typed B4 in chat: Holo slab Charizard. Assigning picks by themselves is switched off, so confirm it here.')
  expect(picked).toHaveTextContent('Item not recognised') // a product was picked: it stays under its usual heading
  const none = screen.getByTestId('review-12')
  expect(none).toHaveTextContent('Did not pick')
  expect(none).toHaveTextContent('no shelf spot from this winner before the show ended')
  expect(screen.getByTestId('review-13')).toHaveTextContent('Typed D7. No product is on D7 for this show.')
  expect(screen.getByTestId('review-13')).toHaveTextContent('Pick needs a person')
  expect(screen.getByTestId('review-14')).toHaveTextContent('Typed B4 and C3: more spots than this win takes, so none was chosen.')
  expect(screen.getByTestId('review-15')).toHaveTextContent('Whatnot has not confirmed this win as paid')
  expect(screen.getByTestId('review-15')).toHaveTextContent("the laptop's clock could not be checked")
  // No code reaches the page.
  for (const code of ['unknown_code', 'unconfirmed', 'assign_sku']) expect(document.body.textContent).not.toContain(code)
  // One press confirms what the winner picked.
  fireEvent.click(picked.querySelector('[data-testid="apply-proposal"]')!)
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0]).toEqual({ url: '/api/review/11/resolve', body: { action: 'apply_proposal' } })
})

test('a two for one says both spots, and when the winner picked fewer than the win may hold', async () => {
  const win = (id: number, pick: Record<string, unknown>): ReviewItem => ({ ...item, id, proposal: { action: 'assign_sku', skuId: 4, pick } })
  mount(
    [
      win(21, { state: 'product', spot: 'B4', skuId: 4, name: 'Red bundle', extra: [{ spot: 'C3', skuId: 5, name: 'Blue bundle' }], allowed: 2, held: ['off'] }),
      win(22, { state: 'product', spot: 'B4', skuId: 4, name: 'Red bundle', allowed: 2, held: ['short'] }),
    ],
    '/app/review/3',
  )
  expect(await screen.findByTestId('review-21')).toHaveTextContent('Typed B4 and C3 in chat: Red bundle + Blue bundle.')
  expect(screen.getByTestId('review-22')).toHaveTextContent('this win may hold 2 products and the winner picked 1')
})

test('only a win Whatnot says is paid with its product to pick loses "Ignore"; nothing offers to cancel', async () => {
  const waiting = (id: number, over: Partial<Sale>): ReviewItem => ({
    ...item,
    id,
    sale: { id: 50 + id, showId: 3, showDate: '2026-10-24', buyer: `made_up_${id}`, sku: null, item: 'mystery box', quantity: 1, priceCents: 1200, auctionType: '', status: 'detected', statusReason: null, flagged: true, giftCount: 0, orderId: 1, externalOrderId: null, paidAt: null, seq: 3, rawText: null, source: 'chat', wonAt: null, createdAt: '2026-10-25T01:38:06Z', ...over } as Sale,
  })
  const posts = mount(
    [
      // Read from chat only (Compare only, not connected, or not applied yet): Ignore, as before.
      waiting(31, { toPick: false }),
      // Paid on Whatnot, product to pick: named here or nowhere.
      waiting(32, { externalOrderId: '9000', source: 'whatnot', toPick: true }),
      // Paid on Whatnot, but its listing is "not one of ours": the server says it is not to pick.
      waiting(33, { externalOrderId: '9001', source: 'whatnot', toPick: false }),
    ],
    '/app/review/3',
  )
  const chat = await screen.findByTestId('review-31')
  const paid = screen.getByTestId('review-32')
  const off = screen.getByTestId('review-33')
  const labels = (card: HTMLElement) => Array.from(card.querySelectorAll('button')).map((b) => b.textContent)
  expect(labels(chat)).toContain('Ignore')
  expect(labels(off)).toContain('Ignore')
  expect(labels(paid)).not.toContain('Ignore')
  for (const card of [chat, paid, off]) expect(card.querySelector('[data-testid="not-a-sale"]')).toBeNull()
  fireEvent.click(Array.from(chat.querySelectorAll('button')).find((b) => b.textContent === 'Ignore')!)
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0]).toEqual({ url: '/api/review/31/resolve', body: { action: 'dismiss' } })
})

test('a win made before the laptop recorded any chat is not read as "did not pick"', async () => {
  mount([{ ...item, id: 41, proposal: { action: 'none', pick: { state: 'not_recorded' } } }], '/app/review/3')
  const card = await screen.findByTestId('review-41')
  expect(card).toHaveTextContent('No laptop was recording the chat yet when this lot was won')
  expect(card).not.toHaveTextContent('Did not pick')
})

test('a declined payment whose win was paid on a retry offers only "Keep declined", and says why', async () => {
  // Made-up buyer. The first sale is declined; the buyer paid the win in a later order (sale 61).
  const declined = { id: 60, item: 'CHOOSE ANY PRODUCT YOU WANT #9', status: 'payment_failed', sku: null, paidOnRetry: 61 } as Sale
  const still = { id: 62, item: 'Red bundle', status: 'payment_failed', sku: { id: 1, code: 'RED', name: '', productName: 'Red bundle' }, paidOnRetry: null } as Sale
  const posts = mount(
    [
      { ...item, reason: 'payment_declined', summary: "made_up_cy's payment was declined for 1 × CHOOSE ANY PRODUCT YOU WANT #9 ($27.00).", sale: declined },
      { ...item, id: 8, reason: 'payment_declined', summary: "made_up_di's payment was declined for 1 × Red bundle ($25.00).", sale: still },
    ],
    '/app/review/3',
  )
  const card = await screen.findByTestId('review-7')
  expect(within(card).getByTestId('paid-on-retry-note')).toHaveTextContent('paid for this win in a later order on Whatnot')
  expect(within(card).queryByTestId('mark-paid-after-decline')).toBeNull()
  fireEvent.click(within(card).getByRole('button', { name: 'Keep declined' }))
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0]).toEqual({ url: '/api/review/7/resolve', body: { action: 'dismiss' } })
  // A decline nobody paid for keeps "They paid after all".
  expect(within(screen.getByTestId('review-8')).getByTestId('mark-paid-after-decline')).toBeInTheDocument()
})
