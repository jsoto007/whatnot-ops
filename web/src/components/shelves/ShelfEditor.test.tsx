import { fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router'
import { ShelfEditor } from './ShelfEditor'

const spot = (code: string, over: Record<string, unknown> = {}) => ({ spot: code, number: Number(code.slice(1)), skuId: null, code: null, name: null, inUse: false, quantity: null, ...over })
const holo = { skuId: 4, code: 'HOLO', name: 'Holo slab Charizard', inUse: true }
const red = { skuId: 5, code: 'RED', name: 'Red bundle', inUse: true }
// A1 HOLO (4 on it) and A2 empty on the top shelf; A3 RED (5 on it) below.
const unitA = { letter: 'A', shelves: [[spot('A1', { ...holo, quantity: 4 }), spot('A2')], [spot('A3', { ...red, quantity: 5 })]] }
const products = [
  { id: 1, name: 'Holo slab', notes: null, active: true, skus: [{ id: 4, productId: 1, code: 'HOLO', name: 'Charizard', active: true, available: 3, onHand: 3, reserved: 0, aliases: [] }] },
  { id: 2, name: 'Red bundle', notes: null, active: true, skus: [{ id: 5, productId: 2, code: 'RED', name: '', active: true, available: -2, onHand: 0, reserved: 2, aliases: [] }] },
]

type Read = { version: number; units?: unknown[]; hasWins?: boolean; liveWithWins?: string[]; typedSpots?: string[] | null }

/** The shop's Shelves page; `put` answers a save, `copy` a copy. */
function mount(read: Read, opts: { put?: (body: unknown) => Response; canEdit?: boolean; fail?: boolean } = {}) {
  const state = { version: read.version, units: read.units ?? [unitA], puts: [] as unknown[], copies: [] as unknown[] }
  const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/auth/csrf') return reply({ token: 't' })
      if (url === '/api/shelves' && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body))
        state.puts.push(body)
        if (opts.put) return opts.put(body)
        state.version += 1
        return reply({ layout: { version: state.version, units: state.units } })
      }
      if (url === '/api/shelves') {
        if (opts.fail) return reply({ error: 'Something went wrong.' }, 500)
        return reply({ layout: { version: state.version, units: state.units }, hasWins: read.hasWins ?? false, liveWithWins: read.liveWithWins ?? [], typedSpots: read.typedSpots === undefined ? [] : read.typedSpots })
      }
      if (url === '/api/shelves/copy' && init?.method === 'POST') {
        state.copies.push(JSON.parse(String(init.body)))
        state.version += 1
        state.units = [...state.units, { letter: 'B', shelves: [[spot('B1'), spot('B2')], [spot('B3')]] }, { letter: 'D', shelves: [[spot('D1')]] }]
        return reply({ layout: { version: state.version, units: state.units }, came: 2 })
      }
      if (url === '/api/shelves/sources') {
        return reply({
          sources: [
            { kind: 'shop', units: 2, letters: ['A', 'C'] },
            { kind: 'show', showId: 2, date: '2026-11-10', title: 'Tech Drop', units: 2, letters: ['A', 'D'] },
          ],
        })
      }
      if (url === '/api/shows/2/shelves') return reply({ shelves: [], layout: { version: 3, units: [{ letter: 'A', shelves: [[spot('A1'), spot('A2')], [spot('A3')]] }, { letter: 'D', shelves: [[spot('D1')]] }] }, hasWins: false, typedSpots: [] })
      if (url === '/api/products') return reply({ products })
      return reply({}, 404)
    }),
  )
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <ShelfEditor canEdit={opts.canEdit ?? true} />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return state
}

test('a manager lays out a spot: searches a product, sees its stock, sets the count and saves', async () => {
  const state = mount({ version: 0, units: [] })
  expect(await screen.findByText(/No shelving units yet/)).toBeInTheDocument()
  expect(screen.getByRole('heading', { level: 1, name: 'Shelving units' })).toBeInTheDocument()
  // Save sits in the spot panel, ready before any spot is chosen.
  expect(within(screen.getByTestId('spot-panel')).getByRole('button', { name: 'Save shelves' })).toBeDisabled()

  fireEvent.click(screen.getByRole('button', { name: '+ Add unit' }))
  // A new unit: one shelf of four spots, numbered from the top shelf, left to right.
  expect(screen.getAllByRole('button', { name: /^A\d: empty/ }).map((b) => b.getAttribute('aria-label')?.slice(0, 2))).toEqual(['A1', 'A2', 'A3', 'A4'])
  fireEvent.click(screen.getByRole('button', { name: 'A2: empty, add a product' }))
  const panel = screen.getByTestId('spot-panel')
  expect(within(panel).getByRole('heading', { name: 'Spot A2 · unit A, shelf 1, second from the left' })).toBeInTheDocument()
  const box = within(panel).getByRole('searchbox', { name: 'Product on this spot' })
  fireEvent.change(box, { target: { value: 'red' } })
  // Every match says its stock, in words: an oversold product says how many are short.
  expect(await within(panel).findByRole('option', { name: /Red bundle RED 2 short/ })).toBeInTheDocument()
  fireEvent.change(box, { target: { value: 'holo' } })
  fireEvent.click(within(panel).getByRole('option', { name: /Holo slab Charizard HOLO 3 in stock/ }))
  expect(within(panel).getByRole('option', { name: /Holo slab Charizard/ })).toHaveAttribute('aria-selected', 'true')
  fireEvent.click(within(panel).getByRole('button', { name: 'One more' }))
  fireEvent.click(within(panel).getByRole('button', { name: 'One more' }))
  expect(screen.getByTestId('shelf-version')).toHaveTextContent('NOT SAVED')
  fireEvent.click(within(panel).getByRole('button', { name: 'Save shelves' }))

  expect(await screen.findByText('Shelves saved. Every show uses them from now on.')).toBeInTheDocument()
  // The whole layout, with the version it read: an empty spot carries no count.
  expect(state.puts).toEqual([{ version: 0, units: [{ letter: 'A', shelves: [[null, { skuId: 4, quantity: 2 }, null, null]] }] }])
})

test('while a show on now has wins, the board holds to the rule the server keeps', async () => {
  const state = mount({ version: 3, hasWins: true, liveWithWins: ['Tue, Dec 9 · Tech Drop'], typedSpots: ['A1'] })
  const note = await screen.findByTestId('spots-fixed')
  expect(note).toHaveTextContent('Tue, Dec 9 · Tech Drop is on now and has wins, so its spots are fixed.')
  expect(note).toHaveTextContent('A spot a winner typed keeps its product until the show is over.')
  // A1 was typed after a win and keeps its product; A3 was not.
  expect(screen.getByRole('button', { name: 'A1: Holo slab Charizard, 4 on the spot, product fixed' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'A3: Red bundle, 5 on the spot' })).toBeInTheDocument()
  // New spots only at the end of the bottom shelf: a spot added on the top shelf would renumber A3.
  expect(screen.getByRole('button', { name: 'Add a spot to shelf 1 of unit A' })).toBeDisabled()
  expect(screen.getByRole('button', { name: 'Add a spot to shelf 2 of unit A' })).toBeEnabled()
  fireEvent.click(screen.getByRole('button', { name: 'More for unit A' }))
  expect(screen.getByRole('menuitem', { name: 'Remove unit A' })).toBeDisabled()
  expect(screen.getByRole('menuitem', { name: 'Remove the bottom shelf' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: 'More for unit A' }))

  fireEvent.click(screen.getByRole('button', { name: /^A1:/ }))
  let panel = screen.getByTestId('spot-panel')
  expect(panel).toHaveTextContent('A winner typed A1, so its product is fixed while the show is on. Its count can still change.')
  expect(within(panel).queryByRole('searchbox')).toBeNull()
  expect(within(panel).getByRole('button', { name: 'Empty this spot' })).toBeDisabled()
  fireEvent.click(within(panel).getByRole('button', { name: 'One more' }))
  // An untyped spot's product may change; an empty spot stays: numbers never shift.
  fireEvent.click(screen.getByRole('button', { name: /^A3:/ }))
  panel = screen.getByTestId('spot-panel')
  expect(within(panel).getByRole('searchbox', { name: 'Product on this spot' })).toBeInTheDocument()
  expect(within(panel).getByRole('button', { name: 'Empty this spot' })).toBeEnabled()
  fireEvent.click(screen.getByRole('button', { name: /^A2:/ }))
  expect(within(screen.getByTestId('spot-panel')).getByRole('button', { name: 'Remove this spot' })).toBeDisabled()

  fireEvent.click(screen.getByRole('button', { name: 'Save shelves' }))
  expect(await screen.findByText('Shelves saved. The show on now uses them too.')).toBeInTheDocument()
  expect(state.puts).toEqual([{ version: 3, units: [{ letter: 'A', shelves: [[{ skuId: 4, quantity: 5 }, null], [{ skuId: 5, quantity: 5 }]] }] }])
})

test("when a laptop's clock cannot tell who typed what, every spot with a product keeps it", async () => {
  mount({ version: 3, hasWins: true, liveWithWins: ['Tue, Dec 9 · Tech Drop'], typedSpots: null })
  expect(await screen.findByTestId('spots-fixed')).toHaveTextContent("A laptop's clock can't tell who typed what")
  expect(screen.getByRole('button', { name: 'A3: Red bundle, 5 on the spot, product fixed' })).toBeInTheDocument()
  // An empty spot may still get a product: a layout finished late.
  expect(screen.getByRole('button', { name: 'A2: empty, add a product' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /^A3:/ }))
  expect(screen.getByTestId('spot-panel')).toHaveTextContent("A laptop's clock can't tell who typed what, so A3 keeps its product")
})

test('someone saved in between: the change is refused and loading theirs drops it, only when asked', async () => {
  const stale = 'Someone else changed these shelves since you opened them. Reload them and try again.'
  const state = mount({ version: 1 }, {
    put: () => {
      state.version = 2
      return new Response(JSON.stringify({ error: stale }), { status: 409 })
    },
  })
  fireEvent.click(await screen.findByRole('button', { name: /^A1:/ }))
  fireEvent.click(screen.getByRole('button', { name: 'One more' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save shelves' }))
  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent(stale)
  // Still on screen until the person chooses.
  expect(screen.getByTestId('shelf-version')).toHaveTextContent('NOT SAVED')
  fireEvent.click(within(alert).getByRole('button', { name: 'Load the saved shelves (drops your changes)' }))
  expect(screen.getByTestId('shelf-version')).toHaveTextContent('SAVED · V2')
  expect(screen.queryByRole('alert')).toBeNull()
})

test("a change a show on now forbids is refused in words, and the edits stay to fix", async () => {
  const words = 'Tue, Dec 9 · Tech Drop is on now and has wins. A1 keeps its product: a winner typed it after their win.'
  mount({ version: 1 }, { put: () => new Response(JSON.stringify({ error: words }), { status: 409 }) })
  fireEvent.click(await screen.findByRole('button', { name: /^A1:/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Empty this spot' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save shelves' }))
  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent(words)
  expect(within(alert).queryByRole('button')).toBeNull()
  expect(screen.getByTestId('shelf-version')).toHaveTextContent('NOT SAVED')
  expect(screen.getByRole('button', { name: 'A1: empty, add a product' })).toBeInTheDocument()
})

test('a spot removed before any win renumbers the ones after it', async () => {
  const state = mount({ version: 1 })
  fireEvent.click(await screen.findByRole('button', { name: 'A2: empty, add a product' }))
  fireEvent.click(screen.getByRole('button', { name: 'Remove this spot' }))
  // The top shelf now holds A1 only; RED moved up from A3 to A2.
  expect(screen.getByRole('button', { name: 'A2: Red bundle, 5 on the spot' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Save shelves' }))
  expect(await screen.findByText('Shelves saved. Every show uses them from now on.')).toBeInTheDocument()
  expect(state.puts).toEqual([{ version: 1, units: [{ letter: 'A', shelves: [[{ skuId: 4, quantity: 4 }], [{ skuId: 5, quantity: 5 }]] }] }])
})

test('a unit moves by its grip with the arrow keys, keeping its letter and the focus', async () => {
  const state = mount({ version: 1, units: [unitA, { letter: 'B', shelves: [[spot('B1')]] }] })
  const grip = await screen.findByRole('button', { name: /^Move unit A/ })
  grip.focus()
  fireEvent.keyDown(grip, { key: 'ArrowRight' })
  expect(screen.getAllByRole('region', { name: /^Unit / }).map((r) => r.getAttribute('aria-label'))).toEqual(['Unit B', 'Unit A'])
  expect(document.activeElement).toBe(screen.getByRole('button', { name: /^Move unit A/ }))
  expect(screen.getByText('Unit A moved to place 2 of 2.')).toBeInTheDocument()
  // Moving never renumbers: A's spots keep their codes.
  expect(screen.getByRole('button', { name: 'A3: Red bundle, 5 on the spot' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Save shelves' }))
  await screen.findByText('Shelves saved. Every show uses them from now on.')
  expect((state.puts[0] as { units: { letter: string }[] }).units.map((u) => u.letter)).toEqual(['B', 'A'])
})

test("copying units into the shop's shelves says beforehand which letter each will have", async () => {
  const state = mount({ version: 2, units: [unitA, { letter: 'C', shelves: [[spot('C1')]] }] })
  fireEvent.click(await screen.findByRole('button', { name: 'Copy units…' }))
  const dialog = await screen.findByRole('dialog', { name: 'Copy shelving units' })
  expect(dialog).toHaveTextContent("Into the shop's shelves, which every show uses.")
  // A show's units come first and ticked: A is taken here, so it will be B; D keeps its letter.
  expect(await within(dialog).findByText('2 shelves · 3 spots')).toBeInTheDocument()
  expect(within(dialog).getByRole('radio', { name: /Tech Drop/ })).toBeChecked()
  expect(within(dialog).getByTestId('copy-preview')).toHaveTextContent('A is taken here, so it comes as B.')
  fireEvent.click(within(dialog).getByRole('radio', { name: 'Shelves only, spots empty' }))
  fireEvent.click(within(dialog).getByRole('button', { name: 'Copy 2 units' }))
  expect(await screen.findByText('Copied 2 units: A → B, D.')).toBeInTheDocument()
  expect(state.copies).toEqual([{ from: 2, to: 'shop', letters: ['A', 'D'], products: false }])
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(screen.getByRole('region', { name: 'Unit B' })).toBeInTheDocument()
})

test('someone who cannot lay out the shelves reads them, with nothing to change', async () => {
  mount({ version: 1 }, { canEdit: false })
  expect(await screen.findByRole('group', { name: 'A1: Holo slab Charizard, 4 on the spot' })).toBeInTheDocument()
  expect(screen.queryByTestId('spot-panel')).toBeNull()
  expect(screen.queryByRole('button', { name: '+ Add unit' })).toBeNull()
  expect(screen.queryByRole('button', { name: /^Move unit/ })).toBeNull()
})

test('a failed shelves read offers nothing that would save over the saved layout', async () => {
  mount({ version: 1 }, { fail: true })
  expect(await screen.findByText('Something went wrong.')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '+ Add unit' })).toBeNull()
  expect(screen.queryByRole('button', { name: 'Save shelves' })).toBeNull()
})
