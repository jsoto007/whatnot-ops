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
