import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, test, vi } from 'vitest'
import type { WhatnotStatus } from '../../../lib/api'
import { WhatnotBanner, WhatnotConnection } from './WhatnotConnection'

const base: WhatnotStatus = {
  configured: true,
  connected: false,
  username: null,
  connectedAt: null,
  lastCheckedAt: null,
  problem: null,
  ordersMode: 'shadow',
  webhooks: { configured: false, url: null, lastEventAt: null },
  sync: [],
}
const connected: WhatnotStatus = {
  ...base,
  connected: true,
  username: 'think_electronics',
  connectedAt: '2026-11-10T20:00:00Z',
  lastCheckedAt: new Date().toISOString(),
  webhooks: { configured: true, url: 'https://ops.example/api/webhooks/whatnot', lastEventAt: null, waiting: 0 },
  sync: [
    { resource: 'orders', lastOkAt: new Date().toISOString(), failing: false },
    { resource: 'shipments', lastOkAt: null, failing: true },
    { resource: 'orders_backfill', lastOkAt: null, failing: false },
    { resource: 'some_new_thing', lastOkAt: null, failing: false },
  ],
}

function open(status: WhatnotStatus, manage: boolean, after?: WhatnotStatus) {
  const calls: string[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/auth/csrf') return new Response(JSON.stringify({ token: 't' }))
      calls.push(`${init?.method ?? 'GET'} ${url}`)
      const body = init?.method && init.method !== 'GET' ? (after ?? status) : status
      return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }),
  )
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <WhatnotConnection manage={manage} />
    </QueryClientProvider>,
  )
  return calls
}

afterEach(() => vi.unstubAllGlobals())

test('a server with no token says who does what, with no setting named', async () => {
  open({ ...base, configured: false }, true)
  const state = await screen.findByTestId('whatnot-state')
  expect(state.textContent).toContain('Your developer adds')
  expect(state.textContent).not.toMatch(/WHATNOT_|API_TOKEN|\benv\b/)
  expect(screen.queryByTestId('whatnot-connect')).toBeNull()
})

test('the owner connects; a manager is told the owner can', async () => {
  const calls = open(base, true, connected)
  fireEvent.click(await screen.findByTestId('whatnot-connect'))
  await waitFor(() => expect(screen.getByTestId('whatnot-state').textContent).toContain('Connected as @think_electronics'))
  expect(calls).toContain('POST /api/whatnot/connect')
})

test('a manager sees the state but no connect button', async () => {
  open(base, false)
  await screen.findByTestId('whatnot-state')
  expect(screen.queryByTestId('whatnot-connect')).toBeNull()
  expect(screen.getByText("The shop's owner can connect it.")).toBeTruthy()
})

test('connected: who, the address to give Whatnot, and what was read, all in words', async () => {
  open(connected, true)
  expect((await screen.findByTestId('whatnot-state')).textContent).toContain('Connected as @think_electronics')
  expect(screen.getByTestId('whatnot-webhook-url').textContent).toBe('https://ops.example/api/webhooks/whatnot')
  expect(screen.getByTestId('whatnot-webhooks').textContent).toContain('Nothing received from Whatnot yet.')
  const rows = screen.getByTestId('whatnot-sync').textContent ?? ''
  expect(rows).toContain('Orders and payments')
  expect(rows).toContain('Shipments and trackingnot yet · the last try did not work')
  expect(rows).toContain('Orders from earlier days')
  expect(rows).not.toContain('orders_backfill')
  expect(rows).toContain('Other') // an unknown code never shows as itself
  expect(rows).not.toContain('some_new_thing')
})

test('a rejected token reads as what to do, never as a code', async () => {
  open({ ...connected, problem: 'token_rejected' }, false)
  const state = await screen.findByTestId('whatnot-state')
  expect(state.textContent).toContain('no longer accepts the access token')
  expect(state.textContent).not.toContain('token_rejected')
  expect(screen.queryByTestId('whatnot-disconnect')).toBeNull() // owner only
  expect(screen.queryByTestId('whatnot-webhook-url')).toBeNull()
})

test('a token for another Whatnot account reads as what to do, never as a code', async () => {
  open({ ...connected, problem: 'wrong_account' }, false)
  const state = await screen.findByTestId('whatnot-state')
  expect(state.textContent).toContain('different Whatnot account')
  expect(state.textContent).not.toContain('wrong_account')
})

test('the banner shows only when the connection needs a person', () => {
  const { rerender } = render(<WhatnotBanner show={false} />)
  expect(screen.queryByTestId('whatnot-banner')).toBeNull()
  rerender(<WhatnotBanner show />)
  expect(screen.getByTestId('whatnot-banner').textContent).toContain('stopped working')
})

test('the banner says in words when reading Whatnot went quiet, to a manager and to packing alike', () => {
  const { rerender } = render(<WhatnotBanner show={false} notice={{ code: 'orders_behind', minutes: 27 }} manager />)
  const banner = screen.getByTestId('whatnot-banner')
  expect(banner.textContent).toContain("Whatnot's newest orders have not reached Sales Ops yet.")
  expect(banner.textContent).toContain('last 27 minutes')
  expect(banner.textContent).toContain('Settings → Whatnot')
  rerender(<WhatnotBanner show={false} notice={{ code: 'orders_behind', minutes: 27 }} manager={false} />)
  expect(screen.getByTestId('whatnot-banner').textContent).toContain('Tell a manager before packing from the slips.')
  expect(screen.getByTestId('whatnot-banner').textContent).not.toContain('Settings')
  rerender(<WhatnotBanner show={false} notice={{ code: 'reads_failing', minutes: 120 }} manager={false} />)
  const failing = screen.getByTestId('whatnot-banner').textContent ?? ''
  expect(failing).toContain('cannot read Whatnot right now')
  expect(failing).toContain('2 hours')
  expect(failing).not.toMatch(/reads_failing|orders_behind|token|Unavailable/)
  rerender(<WhatnotBanner show={false} notice={null} manager />)
  expect(screen.queryByTestId('whatnot-banner')).toBeNull()
})

test('a stopped connection does not send packing to Settings, and wins over a notice', () => {
  render(<WhatnotBanner show notice={{ code: 'orders_behind', minutes: 30 }} manager={false} />)
  const text = screen.getByTestId('whatnot-banner').textContent ?? ''
  expect(text).toContain('stopped working')
  expect(text).toContain("Tell the shop's owner or a manager.")
  expect(text).not.toContain('Settings')
  expect(text).not.toContain('newest orders')
})

test('the owner chooses compare-only or apply-as-they-arrive; a manager only reads it', async () => {
  const calls = open(connected, true, { ...connected, ordersMode: 'auto' })
  const group = await screen.findByTestId('whatnot-mode')
  const [compare, auto] = Array.from(group.querySelectorAll('input')) as HTMLInputElement[]
  expect(compare!.checked).toBe(true)
  fireEvent.click(auto!)
  await waitFor(() => expect((screen.getByTestId('whatnot-mode').querySelectorAll('input')[1] as HTMLInputElement).checked).toBe(true))
  expect(calls).toContain('PATCH /api/whatnot/settings')
})

test('a manager cannot change how orders are used', async () => {
  open(connected, false)
  const group = await screen.findByTestId('whatnot-mode')
  expect(Array.from(group.querySelectorAll('input')).every((i) => (i as HTMLInputElement).disabled)).toBe(true)
})

test('Settings says how many recordings are of shows on another Whatnot account', async () => {
  open({ ...connected, otherAccountRecordings: 3 }, true)
  expect(await screen.findByTestId('whatnot-other-account')).toHaveTextContent(
    '3 recent recordings are of shows on another Whatnot account than the one Sales Ops reads (@think_electronics)',
  )
})

test('the owner adds a second Whatnot account and sets its own way with orders', async () => {
  const two: WhatnotStatus = {
    ...connected,
    accounts: [
      { id: 1, username: 'think_electronics', main: true, connected: true, problem: null, ordersMode: 'shadow', lastCheckedAt: null },
      { id: 2, username: 'second_made_up', main: false, connected: true, problem: null, ordersMode: 'shadow', lastCheckedAt: null },
    ],
  }
  const calls: string[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/auth/csrf') return new Response(JSON.stringify({ token: 't' }))
      calls.push(`${init?.method ?? 'GET'} ${url} ${init?.body ?? ''}`.trim())
      const body =
        url === '/api/whatnot/accounts/available'
          ? { accounts: [{ key: 'k1', username: 'second_made_up' }] }
          : init?.method === 'POST' && url === '/api/whatnot/accounts'
            ? two
            : { ...connected, accounts: [two.accounts![0]] }
      return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }),
  )
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <WhatnotConnection manage />
    </QueryClientProvider>,
  )
  fireEvent.click(await screen.findByTestId('whatnot-account-add'))
  fireEvent.click(await screen.findByTestId('whatnot-account-connect'))
  await waitFor(() => expect(calls).toContain('POST /api/whatnot/accounts {"key":"k1"}'))
  const row = await screen.findByTestId('whatnot-account')
  expect(row.textContent).toContain('@second_made_up')
  fireEvent.change(screen.getByTestId('whatnot-account-mode'), { target: { value: 'auto' } })
  await waitFor(() => expect(calls).toContain('PATCH /api/whatnot/settings {"connectionId":2,"ordersMode":"auto"}'))
})

test('staff see the other accounts but cannot add or remove one', async () => {
  open(
    {
      ...connected,
      accounts: [
        { id: 1, username: 'think_electronics', main: true, connected: true, problem: null, ordersMode: 'shadow', lastCheckedAt: null },
        { id: 2, username: 'second_made_up', main: false, connected: true, problem: 'token_missing', ordersMode: 'shadow', lastCheckedAt: null },
      ],
    },
    false,
  )
  const row = await screen.findByTestId('whatnot-account')
  expect(row.textContent).toContain('@second_made_up')
  expect(screen.queryByTestId('whatnot-account-add')).toBeNull()
  expect(screen.queryByTestId('whatnot-account-remove')).toBeNull()
  expect((screen.getByTestId('whatnot-account-mode') as HTMLSelectElement).disabled).toBe(true)
})
