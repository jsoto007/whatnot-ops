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

type Read = { version: number; units?: unknown[]; hasWins?: boolean; liveWithWins?: string[]; onNow?: string[]; boards?: unknown[] }
type Move = { key: string; show: string; code: string; was: string | null; now: string | null; gone: boolean }

/** The shop's Shelves page; `put` answers a save, `copy` a copy. */
function mount(read: Read, opts: { put?: (body: unknown) => Response; copy?: (body: unknown) => Response | null; canEdit?: boolean; fail?: boolean; boardFailsAfter?: number } = {}) {
  const state = { version: read.version, units: read.units ?? [unitA], puts: [] as unknown[], copies: [] as unknown[], boardReads: 0 }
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
        return reply({ layout: { version: state.version, units: state.units }, hasWins: read.hasWins ?? false, liveWithWins: read.liveWithWins ?? [], onNow: read.onNow ?? read.liveWithWins ?? [] })
      }
      if (url === '/api/shelves/board') {
        state.boardReads += 1
        if (opts.boardFailsAfter !== undefined && state.boardReads > opts.boardFailsAfter) return reply({ error: 'Something went wrong.' }, 500)
        return reply({ boards: read.boards ?? [] })
      }
      if (url === '/api/shelves/copy' && init?.method === 'POST') {
        const body = JSON.parse(String(init.body))
        state.copies.push(body)
        const answer = opts.copy?.(body)
        if (answer) return answer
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

const SHOW = 'Tue, Dec 9 · Tech Drop'
const ASKED = 'This changes what winners picked. Look at those picks, then save again to go ahead.'

/**
 * The server's answer to a save or copy while a show on now has wins (shelf_layouts.PicksMoved):
 * the picks it changes (`moves(body)`), 409 and nothing written until the body names them all.
 */
function asks(moves: (body: { acknowledged?: string[] }) => Move[], saved: () => Response, unknownTyped = false) {
  return (raw: unknown) => {
    const body = raw as { acknowledged?: string[] }
    const changed = moves(body)
    if (changed.every((m) => body.acknowledged?.includes(m.key))) return saved()
    return new Response(JSON.stringify({ error: ASKED, picksMoved: changed, unknownTyped }), { status: 409 })
  }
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
  expect(state.puts).toEqual([{ version: 0, units: [{ letter: 'A', shelves: [[null, { skuId: 4, quantity: 2 }, null, null]] }], acknowledged: [] }])
})

test('while a show on now has wins, every edit is allowed, and a save that changes a pick asks first', async () => {
  const emptied: Move = { key: '7:A1:4>0', show: SHOW, code: 'A1', was: 'Holo slab Charizard', now: null, gone: false }
  const state = mount(
    { version: 3, hasWins: true, liveWithWins: [SHOW] },
    {
      // The server decides: here, only emptying the typed A1 changes a pick.
      put: asks(
        (b) => ((b as { units: { shelves: unknown[][] }[] }).units[0].shelves[0][0] === null ? [emptied] : []),
        () => {
          state.version += 1
          return new Response(JSON.stringify({ layout: { version: state.version, units: state.units } }))
        },
      ),
    },
  )
  const note = await screen.findByTestId('live-wins')
  expect(note).toHaveTextContent('Tue, Dec 9 · Tech Drop is on now and has wins.')
  expect(note).toHaveTextContent("If a save changes a spot a winner typed, you'll see which picks it changes before it saves.")
  // Nothing is held: products, spots, shelves and units all change.
  expect(screen.getByRole('button', { name: 'A1: Holo slab Charizard, 4 on the spot' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Add a spot to shelf 1 of unit A' })).toBeEnabled()
  fireEvent.click(screen.getByRole('button', { name: 'More for unit A' }))
  expect(screen.getByRole('menuitem', { name: 'Remove unit A' })).toBeEnabled()
  expect(screen.getByRole('menuitem', { name: 'Remove the bottom shelf' })).toBeEnabled()
  fireEvent.click(screen.getByRole('button', { name: 'More for unit A' }))

  // A count on A1 and A3 emptied: the server says no pick changes, so it saves at once.
  fireEvent.click(screen.getByRole('button', { name: /^A1:/ }))
  fireEvent.click(within(screen.getByTestId('spot-panel')).getByRole('button', { name: 'One more' }))
  fireEvent.click(screen.getByRole('button', { name: /^A3:/ }))
  fireEvent.click(within(screen.getByTestId('spot-panel')).getByRole('button', { name: 'Empty this spot' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save shelves' }))
  expect(await screen.findByText('Shelves saved. The show on now uses them too.')).toBeInTheDocument()
  expect(screen.queryByTestId('picks-moved')).toBeNull()
  expect(state.puts).toEqual([{ version: 3, units: [{ letter: 'A', shelves: [[{ skuId: 4, quantity: 5 }, null], [null]] }], acknowledged: [] }])

  // Emptying the typed A1: the server lists that pick and writes nothing; going back keeps the edit.
  fireEvent.click(screen.getByRole('button', { name: /^A1:/ }))
  fireEvent.click(within(screen.getByTestId('spot-panel')).getByRole('button', { name: 'Empty this spot' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save shelves' }))
  let asked = await screen.findByTestId('picks-moved')
  expect(screen.getByRole('dialog', { name: 'Change what winners picked?' })).toHaveTextContent('Tue, Dec 9 · Tech Drop is on now.')
  expect(within(asked).getAllByRole('listitem').map((li) => li.textContent)).toEqual(['A1Holo slab Charizard → becomes empty'])
  expect(asked).toHaveTextContent('A winner typed each of these.')
  expect(screen.queryByRole('alert')).toBeNull() // a question, not an error
  fireEvent.click(screen.getByRole('button', { name: 'Go back' }))
  expect(screen.queryByTestId('picks-moved')).toBeNull()
  expect(screen.getByTestId('shelf-version')).toHaveTextContent('NOT SAVED')
  // Asked again, saved anyway: the save names what it was shown.
  fireEvent.click(screen.getByRole('button', { name: 'Save shelves' }))
  asked = await screen.findByTestId('picks-moved')
  fireEvent.click(screen.getByRole('button', { name: 'Save anyway' }))
  expect(await screen.findByText('Shelves saved. The show on now uses them too.')).toBeInTheDocument()
  expect(state.puts).toHaveLength(4)
  // (The mock answers every save with the units it began with: A3 is Red bundle again.)
  expect(state.puts[3]).toEqual({ version: 4, units: [{ letter: 'A', shelves: [[null, null], [{ skuId: 5, quantity: 5 }]] }], acknowledged: ['7:A1:4>0'] })
})

test('a spot taken away renumbers the spots after it, so a typed pick there is named as gone', async () => {
  const gone: Move = { key: '7:A3:5>gone', show: SHOW, code: 'A3', was: 'Red bundle', now: null, gone: true }
  const state = mount(
    { version: 3, hasWins: true, liveWithWins: [SHOW] },
    {
      put: asks(
        () => [gone],
        () => new Response(JSON.stringify({ layout: { version: 4, units: state.units } })),
      ),
    },
  )
  fireEvent.click(await screen.findByRole('button', { name: 'A2: empty, add a product' }))
  fireEvent.click(screen.getByRole('button', { name: 'Remove this spot' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save shelves' }))
  const asked = await screen.findByTestId('picks-moved')
  expect(within(asked).getAllByRole('listitem').map((li) => li.textContent)).toEqual(['A3Red bundle → becomes no spot (it goes away)'])
  fireEvent.click(screen.getByRole('button', { name: 'Save anyway' }))
  expect(await screen.findByText('Shelves saved. The show on now uses them too.')).toBeInTheDocument()
  expect(state.puts[1]).toEqual({ version: 3, units: [{ letter: 'A', shelves: [[{ skuId: 4, quantity: 4 }], [{ skuId: 5, quantity: 5 }]] }], acknowledged: ['7:A3:5>gone'] })
})

test("when a laptop's clock cannot tell who typed what, the list says why it holds every changed spot", async () => {
  const moved: Move = { key: '7:A3:5>0', show: SHOW, code: 'A3', was: 'Red bundle', now: null, gone: false }
  mount({ version: 3, hasWins: true, liveWithWins: [SHOW] }, { put: asks(() => [moved], () => new Response('{}'), true) })
  fireEvent.click(await screen.findByRole('button', { name: /^A3:/ }))
  fireEvent.click(within(screen.getByTestId('spot-panel')).getByRole('button', { name: 'Empty this spot' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save shelves' }))
  const asked = await screen.findByTestId('picks-moved')
  expect(within(asked).getAllByRole('listitem').map((li) => li.textContent)).toEqual(['A3Red bundle → becomes empty'])
  expect(asked).toHaveTextContent("A laptop's clock can't tell who typed what, so this lists every spot whose product changes.")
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

test('a spot removed before any win renumbers the ones after it', async () => {
  const state = mount({ version: 1 })
  fireEvent.click(await screen.findByRole('button', { name: 'A2: empty, add a product' }))
  fireEvent.click(screen.getByRole('button', { name: 'Remove this spot' }))
  // The top shelf now holds A1 only; RED moved up from A3 to A2.
  expect(screen.getByRole('button', { name: 'A2: Red bundle, 5 on the spot' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Save shelves' }))
  expect(await screen.findByText('Shelves saved. Every show uses them from now on.')).toBeInTheDocument()
  expect(state.puts).toEqual([{ version: 1, units: [{ letter: 'A', shelves: [[{ skuId: 4, quantity: 4 }], [{ skuId: 5, quantity: 5 }]] }], acknowledged: [] }])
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
  expect(state.copies).toEqual([{ from: 2, to: 'shop', letters: ['A', 'D'], products: false, acknowledged: [] }])
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(screen.getByRole('region', { name: 'Unit B' })).toBeInTheDocument()
})

test('a copy that would change a pick in a show on now asks first, and copies anyway when told', async () => {
  const filled: Move = { key: '7:B2:0>5', show: SHOW, code: 'B2', was: null, now: 'Red bundle', gone: false }
  const state = mount(
    { version: 2, hasWins: true, liveWithWins: [SHOW], units: [unitA, { letter: 'C', shelves: [[spot('C1')]] }] },
    {
      // Copied (the mock's usual answer) only once the copy names the pick it was shown.
      copy: (b) => ((b as { acknowledged: string[] }).acknowledged.includes(filled.key) ? null : new Response(JSON.stringify({ error: ASKED, picksMoved: [filled], unknownTyped: false }), { status: 409 })),
    },
  )
  fireEvent.click(await screen.findByRole('button', { name: 'Copy units…' }))
  const dialog = await screen.findByRole('dialog', { name: 'Copy shelving units' })
  await within(dialog).findByText('2 shelves · 3 spots')
  fireEvent.click(within(dialog).getByRole('button', { name: 'Copy 2 units' }))
  // Nothing copied yet: the dialog lists the pick, and the button now says what it will do.
  const asked = await within(dialog).findByTestId('copy-picks')
  expect(asked).toHaveTextContent('Tue, Dec 9 · Tech Drop is on now.')
  expect(within(asked).getAllByRole('listitem').map((li) => li.textContent)).toEqual(['B2Empty → becomes Red bundle'])
  // Another choice is another copy: asked again, from the start.
  fireEvent.click(within(dialog).getByRole('radio', { name: 'Shelves only, spots empty' }))
  expect(within(dialog).queryByTestId('copy-picks')).toBeNull()
  fireEvent.click(within(dialog).getByRole('radio', { name: 'Shelves and products' }))
  fireEvent.click(within(dialog).getByRole('button', { name: 'Copy 2 units' }))
  await within(dialog).findByTestId('copy-picks')
  fireEvent.click(within(dialog).getByRole('button', { name: 'Copy anyway' }))
  expect(await screen.findByText('Copied 2 units: A → B, D.')).toBeInTheDocument()
  expect(state.copies.map((c) => (c as { acknowledged: string[] }).acknowledged)).toEqual([[], [], ['7:B2:0>5']])
})

test('while a show is on now, anyone opens the full-screen board: each spot says how many are left', async () => {
  // A1 had 4 put there and 2 winners typed it; A3 had 5 and 6 typed it; A2 is empty.
  const board = { showId: 7, show: SHOW, layout: { version: 3, units: [unitA] }, picked: { A1: 2, A3: 6, A2: 1 }, unread: false }
  mount({ version: 3, onNow: [SHOW], boards: [board] }, { canEdit: false })
  fireEvent.click(await screen.findByRole('button', { name: 'Full-screen board' }))
  const live = await screen.findByRole('dialog', { name: 'Live shelves board' })
  expect(await within(live).findByRole('heading', { level: 1, name: SHOW })).toBeInTheDocument()
  expect(live).toHaveTextContent('Counts go down as winners type a spot in chat after their win. Not confirmed yet; nothing here moves stock.')
  expect(await within(live).findByRole('group', { name: 'A1: Holo slab Charizard, 2 left' })).toHaveTextContent('A1LOWHolo slab Charizard2left')
  expect(within(live).getByRole('group', { name: 'A3: Red bundle, 1 more picked than were there' })).toHaveTextContent('A3OVERRed bundle1over')
  expect(within(live).getByRole('group', { name: 'A2: empty' })).toHaveTextContent('Empty spot')
  expect(within(live).getByText('1 low')).toBeInTheDocument()
  expect(within(live).getByText('1 over')).toBeInTheDocument()
  expect(within(live).queryByText(/gone$/)).toBeNull()
  expect(within(live).getByText('2 shelves · 2 left on it')).toBeInTheDocument()
  expect(within(live).getByRole('button', { name: 'Exit full screen' })).toHaveFocus()
  fireEvent.click(within(live).getByRole('button', { name: 'Exit full screen' }))
  expect(screen.queryByRole('dialog', { name: 'Live shelves board' })).toBeNull()
})

test('a board that cannot refresh says its counts are old instead of keeping them quietly', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  try {
    const board = { showId: 7, show: SHOW, layout: { version: 3, units: [unitA] }, picked: { A1: 2 }, unread: false }
    const state = mount({ version: 3, onNow: [SHOW], boards: [board] }, { boardFailsAfter: 1 })
    fireEvent.click(await screen.findByRole('button', { name: 'Full-screen board' }))
    const live = await screen.findByRole('dialog', { name: 'Live shelves board' })
    expect(await within(live).findByRole('group', { name: 'A1: Holo slab Charizard, 2 left' })).toBeInTheDocument()
    expect(within(live).queryByRole('alert')).toBeNull()
    await vi.advanceTimersByTimeAsync(5_000)
    expect(await within(live).findByRole('alert')).toHaveTextContent('NOT UPDATING: these counts are old')
    expect(state.boardReads).toBe(2)
    // The last counts it had stay on screen, under the warning.
    expect(within(live).getByRole('group', { name: 'A1: Holo slab Charizard, 2 left' })).toBeInTheDocument()
  } finally {
    vi.useRealTimers()
  }
})

test('anyone puts the shelves full screen, show or not, and edits stay on screen', async () => {
  mount({ version: 3 })
  fireEvent.click(await screen.findByRole('button', { name: 'Enter full screen' }))
  const page = screen.getByTestId('shelf-editor')
  expect(page).toHaveClass('bp-full')
  // Still the same page: a unit added here is there after leaving.
  fireEvent.click(screen.getByRole('button', { name: '+ Add unit' }))
  fireEvent.click(screen.getByRole('button', { name: 'Exit full screen' }))
  expect(page).not.toHaveClass('bp-full')
  expect(screen.getByRole('region', { name: 'Unit B' })).toBeInTheDocument()
  expect(screen.getByTestId('shelf-version')).toHaveTextContent('NOT SAVED')
})

test('Escape leaves full screen, but closes a menu or dialog on top of the shelves first', async () => {
  mount({ version: 3 })
  fireEvent.click(await screen.findByRole('button', { name: 'Enter full screen' }))
  const page = screen.getByTestId('shelf-editor')
  fireEvent.click(screen.getByRole('button', { name: 'More for unit A' }))
  fireEvent.keyDown(screen.getByRole('menuitem', { name: 'Move left' }), { key: 'Escape' })
  expect(screen.queryByRole('menu')).toBeNull()
  expect(page).toHaveClass('bp-full')
  fireEvent.click(screen.getByRole('button', { name: 'Copy units…' }))
  fireEvent.keyDown(await screen.findByRole('dialog', { name: 'Copy shelving units' }), { key: 'Escape' })
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(page).toHaveClass('bp-full')
  fireEvent.keyDown(page, { key: 'Escape' })
  expect(page).not.toHaveClass('bp-full')
})

test('leaving the browser\'s own full screen (its Escape) puts the page back', async () => {
  mount({ version: 3 }, { canEdit: false })
  fireEvent.click(await screen.findByRole('button', { name: 'Enter full screen' }))
  fireEvent(document, new Event('fullscreenchange'))
  expect(screen.getByRole('button', { name: 'Enter full screen' })).toBeInTheDocument()
})

test('with no show on now there is no board to open', async () => {
  mount({ version: 3 })
  await screen.findByTestId('shelf-version')
  expect(screen.queryByRole('button', { name: 'Full-screen board' })).toBeNull()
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
