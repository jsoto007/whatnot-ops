import { act, render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { IDLE_POLL_MS, LIVE_POLL_MS, useShowPulse } from './useShowPulse'

let answer: { live: boolean; mark: string }
let asked: string[]

beforeEach(() => {
  vi.useFakeTimers()
  asked = []
  answer = { live: true, mark: 'a' }
  vi.stubGlobal(
    'fetch',
    vi.fn((url: string) => {
      asked.push(url)
      return Promise.resolve(new Response(JSON.stringify(answer), { status: 200, headers: { 'content-type': 'application/json' } }))
    }),
  )
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

function Probe({ id }: { id: string }) {
  useShowPulse(id)
  return null
}

function setup() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const spy = vi.spyOn(qc, 'invalidateQueries')
  render(
    <QueryClientProvider client={qc}>
      <Probe id="7" />
    </QueryClientProvider>,
  )
  return { qc, spy }
}
const tick = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms))
const pulses = () => asked.filter((u) => u.includes('/api/shows/7/pulse')).length

test('polls every few seconds while the show is live, and the first answer refetches nothing', async () => {
  const { spy } = setup()
  await tick(10)
  expect(pulses()).toBe(1)
  await tick(LIVE_POLL_MS)
  await tick(LIVE_POLL_MS)
  expect(pulses()).toBe(3)
  expect(spy).not.toHaveBeenCalled() // same mark every time
})

test('a changed mark refetches only that show page\'s own queries', async () => {
  const { qc, spy } = setup()
  await tick(10)
  qc.setQueryData(['sales', '7'], { sales: [] })
  qc.setQueryData(['sales', '8'], { sales: [] })
  qc.setQueryData(['orders'], {})
  answer = { live: true, mark: 'b' }
  await tick(LIVE_POLL_MS)
  expect(spy).toHaveBeenCalledTimes(1)
  const predicate = (spy.mock.calls[0][0] as unknown as { predicate: (q: { queryKey: unknown[] }) => boolean }).predicate
  expect(predicate({ queryKey: ['sales', '7'] })).toBe(true)
  expect(predicate({ queryKey: ['show', '7'] })).toBe(true)
  expect(predicate({ queryKey: ['events', '7', ''] })).toBe(true)
  expect(predicate({ queryKey: ['sales', '8'] })).toBe(false)
  expect(predicate({ queryKey: ['show-pulse', '7'] })).toBe(false)
  expect(predicate({ queryKey: ['orders'] })).toBe(false)
  await tick(LIVE_POLL_MS) // still 'b': nothing more
  expect(spy).toHaveBeenCalledTimes(1)
})

test('when the show is not live it only checks slowly, and going live is noticed', async () => {
  answer = { live: false, mark: 'a' }
  const { spy } = setup()
  await tick(10)
  await tick(LIVE_POLL_MS * 5)
  expect(pulses()).toBe(1) // no fast polling
  answer = { live: true, mark: 'a' }
  await tick(IDLE_POLL_MS - LIVE_POLL_MS * 5 + 1000) // up to the slow check, not past the next fast one
  expect(pulses()).toBe(2)
  expect(spy).toHaveBeenCalledTimes(1) // it went on air: the page reads again
  await tick(LIVE_POLL_MS)
  expect(pulses()).toBe(3) // and now it polls fast
})

test('polling stops when the show stops being live', async () => {
  const { spy } = setup()
  await tick(10)
  answer = { live: false, mark: 'a' }
  await tick(LIVE_POLL_MS)
  expect(spy).toHaveBeenCalledTimes(1)
  const n = pulses()
  await tick(LIVE_POLL_MS * 5)
  expect(pulses()).toBe(n)
})
