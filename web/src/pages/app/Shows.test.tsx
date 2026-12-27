import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router'
import { afterEach, expect, test, vi } from 'vitest'
import type { Show } from '../../lib/api'
import { Shows } from './Shows'

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
const show = (id: number, over: Partial<Show> = {}): Show => ({ id, key: `k${id}`, date: '2026-12-10', startedAt: '2026-12-10T20:00:00Z', updatedAt: '2026-12-10T22:00:00Z', sourceUrl: null, messageCount: 0, saleCount: 0, empty: false, ...over })

function page(shows: Show[]) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => (url === '/api/shows' ? json({ shows }) : json({ connected: false, live: [], upcoming: [] }))),
  )
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <Shows />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

afterEach(() => vi.unstubAllGlobals())

test('shows with no chat and no sales are hidden until asked for', async () => {
  page([show(1, { messageCount: 812 }), show(2, { empty: true }), show(3, { empty: true }), show(4, { saleCount: 3, recorded: false })])
  const note = await screen.findByTestId('empty-shows')
  expect(note).toHaveTextContent('2 shows with no chat and no sales are hidden.')
  expect(screen.getAllByRole('row')).toHaveLength(3) // header + the two with chat or sales
  fireEvent.click(screen.getByTestId('empty-shows-toggle'))
  expect(screen.getAllByRole('row')).toHaveLength(5)
  expect(screen.getByTestId('empty-shows')).toHaveTextContent('Showing 2 shows with no chat and no sales.')
})

test('nothing is said when no show is empty', async () => {
  page([show(1, { messageCount: 5 })])
  await screen.findByText('5')
  expect(screen.queryByTestId('empty-shows')).toBeNull()
})

test('each show says how much of it was read right, once it is known', async () => {
  const score = { over: true, percent: 87, clean: false, missed: 1 }
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url === '/api/shows') return json({ shows: [1, 2, 3, 4, 5].map((i) => show(i, { messageCount: 5 })) })
      if (url === '/api/shows/scores') return json({ scores: { 1: score, 2: { ...score, percent: 100, clean: true, missed: 0 }, 3: { ...score, over: false, percent: null }, 4: { ...score, percent: 90, missed: null } } })
      return json({ connected: false, live: [], upcoming: [] })
    }),
  )
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <Shows />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  expect(await screen.findByText(/87%/)).toBeInTheDocument()
  expect(screen.getByTestId('score-2')).toHaveTextContent('Clean 100%')
  expect(screen.getByTestId('score-3')).toHaveTextContent('not over yet')
  // What was missed is not known: the share is only of the wins recorded here, and says so.
  expect(screen.getByTestId('score-4')).toHaveTextContent('90% of recorded wins')
  expect(screen.getByTestId('score-1')).not.toHaveTextContent('recorded')
  expect(screen.getByTestId('score-5')).toHaveTextContent('—')
})
