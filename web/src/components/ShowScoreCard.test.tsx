import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, test, vi } from 'vitest'
import type { ShowScore } from '../lib/api'
import { ShowScoreCard } from './ShowScoreCard'

const base: ShowScore = { over: true, percent: 100, clean: true, wins: 10, auto: 10, confirmed: 0, byHand: 0, waiting: 0, leftUnnamed: 0, missed: 0, wrongSuggestion: 0, notInChat: 0, stockOff: null }

function mount(score: ShowScore | null) {
  const fetched = vi.fn(async () => new Response(JSON.stringify({ score }), { status: 200 }))
  vi.stubGlobal('fetch', fetched)
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ShowScoreCard showId="3" />
    </QueryClientProvider>,
  )
  return fetched
}

afterEach(() => vi.unstubAllGlobals())

test('says the share read right and where every other win went, in words', async () => {
  mount({ ...base, percent: 70, clean: false, wins: 18, auto: 10, confirmed: 4, byHand: 3, waiting: 1, missed: 2, wrongSuggestion: 1, notInChat: 5, stockOff: { products: 1, units: 2 } })
  const card = await screen.findByTestId('show-score')
  expect(card).toHaveTextContent('70%')
  expect(card).toHaveTextContent('20 wins') // the two missed ones are counted
  for (const words of ['10 read by itself', '4 suggested right, then confirmed', '3 fixed or named by hand', '1 still waiting', '2 paid on Whatnot, missing here', 'wrong product for 1 win.', '5 wins came only from', 'corrected 1 product it sold, by 2 units']) expect(card).toHaveTextContent(words)
  expect(card).not.toHaveTextContent('Clean show')
  expect(card).not.toHaveTextContent('shipped with no product named')
})

test('a clean show says so', async () => {
  mount(base)
  expect(await screen.findByText('Clean show')).toBeInTheDocument()
})

test('a show still on has no score, and missed wins that are not known are said to be so', async () => {
  mount({ ...base, over: false, percent: null, clean: false, missed: null })
  const card = await screen.findByTestId('show-score')
  expect(card).toHaveTextContent('once the show is over')
  expect(card).not.toHaveTextContent('%')
})

test('missed wins that are not known are never shown as none', async () => {
  mount({ ...base, clean: false, missed: null })
  const card = await screen.findByTestId('show-score')
  expect(card).toHaveTextContent('Missed wins are not known')
  expect(card).toHaveTextContent('of the wins recorded here read right')
})

test('a show with no win shows nothing', async () => {
  const fetched = mount(null)
  await vi.waitFor(() => expect(fetched).toHaveBeenCalled())
  expect(screen.queryByTestId('show-score')).toBeNull()
})
