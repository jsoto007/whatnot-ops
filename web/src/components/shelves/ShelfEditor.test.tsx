import { fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ShelfEditor } from './ShelfEditor'

const spot = (code: string, over: Record<string, unknown> = {}) => ({ spot: code, number: Number(code.slice(1)), skuId: null, code: null, name: null, inUse: false, quantity: null, ...over })
const holo = { skuId: 4, code: 'HOLO', name: 'Holo slab Charizard', inUse: true }
const red = { skuId: 5, code: 'RED', name: 'Red bundle', inUse: true }
// A1 HOLO (4 on it) and A2 empty on the top shelf; A3 RED (5 on it) below.
const layout = (version: number) => ({ version, units: [{ letter: 'A', shelves: [[spot('A1', { ...holo, quantity: 4 }), spot('A2')], [spot('A3', { ...red, quantity: 5 })]] }] })

/** The editor on show 3; `put` answers the save, `reads` counts the layout reads. */
function mount(read: { version: number; hasWins: boolean; typedSpots: string[] | null }, put?: (body: unknown) => Response) {
  const state = { reads: 0, version: read.version, puts: [] as unknown[] }
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/auth/csrf') return new Response(JSON.stringify({ token: 't' }), { status: 200 })
      if (url === '/api/shows/3/shelves/layout' && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body))
        state.puts.push(body)
        return put ? put(body) : new Response(JSON.stringify({ layout: layout(read.version + 1) }), { status: 200 })
      }
      if (url === '/api/shows/3/shelves') {
        state.reads += 1
        return new Response(JSON.stringify({ layout: layout(state.version), hasWins: read.hasWins, typedSpots: read.typedSpots }), { status: 200 })
      }
      if (url === '/api/products') return new Response(JSON.stringify({ products: [] }), { status: 200 })
      return new Response('{}', { status: 404 })
    }),
  )
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <ShelfEditor scope={{ kind: 'show', showId: '3' }} canEdit intro="Shelves" />
    </QueryClientProvider>,
  )
  return state
}

test('once the show has wins, the board holds to the rule the server keeps', async () => {
  const state = mount({ version: 3, hasWins: true, typedSpots: ['A1'] })
  expect(await screen.findByTestId('spots-fixed')).toHaveTextContent('A spot a winner typed keeps its product.')
  // A1 was typed after a win and keeps its product; A3 was not.
  expect(screen.getByRole('button', { name: 'A1: Holo slab Charizard, 4 on the spot, product fixed' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'A3: Red bundle, 5 on the spot' })).toBeInTheDocument()
  // New spots only at the end of the unit: a spot added on the top shelf would renumber A3.
  expect(screen.getByRole('button', { name: 'Add a spot to shelf 1 of unit A' })).toBeDisabled()
  expect(screen.getByRole('button', { name: 'Add a spot to shelf 2 of unit A' })).toBeEnabled()
  fireEvent.click(screen.getByRole('button', { name: 'More for unit A' }))
  expect(screen.getByRole('menuitem', { name: 'Remove unit A' })).toBeDisabled()
  expect(screen.getByRole('menuitem', { name: 'Remove the bottom shelf' })).toBeDisabled()
  expect(screen.getByRole('menuitem', { name: 'Move right' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: 'More for unit A' }))

  fireEvent.click(screen.getByRole('button', { name: /^A1:/ }))
  const panel = screen.getByTestId('spot-panel')
  expect(panel).toHaveTextContent('A winner typed A1, so its product is fixed for this show. Its count can still change.')
  expect(within(panel).queryByRole('combobox')).toBeNull()
  expect(within(panel).getByRole('button', { name: 'Empty this spot' })).toBeDisabled()
  expect(within(panel).getByRole('button', { name: 'Remove this spot' })).toBeDisabled()
  fireEvent.click(within(panel).getByRole('button', { name: 'One more' }))
  // An untyped spot's product may change, but the spot stays: numbers never shift.
  fireEvent.click(screen.getByRole('button', { name: /^A3:/ }))
  expect(within(screen.getByTestId('spot-panel')).getByRole('combobox', { name: 'Product on spot A3' })).toBeInTheDocument()
  expect(within(screen.getByTestId('spot-panel')).getByRole('button', { name: 'Remove this spot' })).toBeDisabled()

  fireEvent.click(screen.getByRole('button', { name: 'Save shelves' }))
  expect(await screen.findByText('Shelves saved.')).toBeInTheDocument()
  expect(state.puts).toEqual([{ version: 3, units: [{ letter: 'A', shelves: [[{ skuId: 4, quantity: 5 }, null], [{ skuId: 5, quantity: 5 }]] }] }])
})

test("when the laptops' clocks cannot tell who typed what, every spot with a product keeps it", async () => {
  mount({ version: 3, hasWins: true, typedSpots: null })
  expect(await screen.findByTestId('spots-fixed')).toHaveTextContent("The laptops' clocks can't tell who typed what")
  expect(screen.getByRole('button', { name: 'A3: Red bundle, 5 on the spot, product fixed' })).toBeInTheDocument()
  // An empty spot may still get a product: a layout finished late.
  expect(screen.getByRole('button', { name: 'A2: empty, add a product' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /^A3:/ }))
  expect(screen.getByTestId('spot-panel')).toHaveTextContent("The laptops' clocks can't tell who typed what, so A3 keeps its product")
})

test('someone saved in between: the change is refused and loading theirs drops it, only when asked', async () => {
  const stale = 'Someone else changed these shelves since you opened them. Reload them and try again.'
  const state = mount({ version: 1, hasWins: false, typedSpots: [] }, () => {
    state.version = 2
    return new Response(JSON.stringify({ error: stale }), { status: 409 })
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

test("a change the show's wins forbid is refused in words, and the edits stay to fix", async () => {
  const words = 'A1 keeps its product: a winner typed it after their win.'
  mount({ version: 1, hasWins: false, typedSpots: [] }, () => new Response(JSON.stringify({ error: words }), { status: 409 }))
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
  const state = mount({ version: 1, hasWins: false, typedSpots: [] })
  fireEvent.click(await screen.findByRole('button', { name: 'A2: empty, add a product' }))
  fireEvent.click(screen.getByRole('button', { name: 'Remove this spot' }))
  // The top shelf now holds A1 only; RED moved up from A3 to A2.
  expect(screen.getByRole('button', { name: 'A2: Red bundle, 5 on the spot' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Save shelves' }))
  expect(await screen.findByText('Shelves saved.')).toBeInTheDocument()
  expect(state.puts).toEqual([{ version: 1, units: [{ letter: 'A', shelves: [[{ skuId: 4, quantity: 4 }], [{ skuId: 5, quantity: 5 }]] }] }])
})
