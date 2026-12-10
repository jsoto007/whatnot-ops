import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'
import type { Product, Sale, Sku } from '../lib/api'
import { ChangeProduct } from './ChangeProduct'
import { GiftToggle } from './GiftToggle'
import { ProductPicker } from './ProductPicker'

const sku = (id: number, productId: number, code: string): Sku => ({ id, productId, code, name: '', priceCents: 100, weightOz: null, onHand: 9, reserved: 0, available: 9, short: 0, lowStockAt: 0, low: false, active: true, aliases: [] })
const products: Product[] = [{ id: 1, name: 'Glow serum', notes: null, active: true, skus: [sku(7, 1, 'GLOW')] }]
// Only what the dialogs read. Buyers are made up.
const sale = { id: 5, showId: 3, item: 'Mystery Pull Bag', itemTitle: 'Mystery Pull Bag', lot: null, rememberName: true, quantity: 1, priceCents: 700, sku: { id: 9, code: 'RED', name: '', productName: 'Red bundle' }, status: 'paid' } as unknown as Sale

function mount(ui: React.ReactElement) {
  const sent: { method: string; url: string; body: Record<string, unknown> }[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === 'POST' || init?.method === 'PATCH') {
        sent.push({ method: init.method, url, body: JSON.parse(String(init.body)) })
        return new Response(JSON.stringify({ giftId: 1, picked: false, alsoResolved: 0 }), { status: 200 })
      }
      if (url === '/api/products') return new Response(JSON.stringify({ products }), { status: 200 })
      if (url === '/api/auth/csrf') return new Response(JSON.stringify({ token: 't' }), { status: 200 })
      return new Response('{}', { status: 404 })
    }),
  )
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>)
  return sent
}

async function pickGlow() {
  const box = screen.getByRole('combobox')
  fireEvent.focus(box)
  fireEvent.change(box, { target: { value: 'glow' } })
  await waitFor(() => expect(screen.getAllByRole('option')).toHaveLength(1))
  fireEvent.click(screen.getByRole('option'))
}

afterEach(() => vi.unstubAllGlobals())

test('the 🎁 button is a toggle: grey when off, golden when on, named "Give as a gift"', () => {
  const seen: boolean[] = []
  const { rerender } = render(<GiftToggle on={false} onChange={(v) => seen.push(v)} />)
  const button = screen.getByRole('button', { name: 'Give as a gift' })
  expect(button).toHaveAttribute('aria-pressed', 'false')
  expect(button).not.toHaveClass('on')
  fireEvent.click(button)
  expect(seen).toEqual([true])
  rerender(<GiftToggle on onChange={(v) => seen.push(v)} />)
  expect(screen.getByRole('button', { name: 'Give as a gift' })).toHaveAttribute('aria-pressed', 'true')
  expect(screen.getByRole('button', { name: 'Give as a gift' })).toHaveClass('on')
})

test('the product picker shows the 🎁 button only where a sale is the target, and gives the product as a gift', async () => {
  const sent = mount(<ProductPicker target={{ sale, buyer: 'buyer_one', showDate: '2026-11-07', reviewId: 11, similar: [] }} giftFor={{ saleId: 5 }} onClose={() => {}} onDone={done} />)
  fireEvent.click(await screen.findByRole('button', { name: 'Give as a gift' }))
  expect(screen.getByRole('button', { name: 'Give as a gift' })).toHaveAttribute('aria-pressed', 'true')
  // With it on, naming options are not offered: the sale's own product is left alone.
  expect(screen.queryByRole('checkbox', { name: /Remember this name/ })).toBeNull()
  await pickGlow()
  expect(screen.getByTestId('stock-note')).toHaveTextContent('1 unit will leave stock as a gift')
  fireEvent.click(screen.getByTestId('use-product'))
  await waitFor(() => expect(sent).toHaveLength(1))
  expect(sent[0]!.method).toBe('POST')
  expect(sent[0]!.url).toBe('/api/orders/sales/5/gift-items')
  expect(sent[0]!.body).toMatchObject({ skuId: 7 })
  expect(typeof sent[0]!.body.requestId).toBe('string') // one id per attempt: a retry gives one gift
  expect(done).toHaveBeenCalledWith('🎁 Glow serum added as a gift for buyer_one.')
})

test('with the 🎁 button off the picker names the product as before', async () => {
  const sent = mount(<ProductPicker target={{ sale, buyer: 'buyer_one', showDate: '2026-11-07', reviewId: 11, similar: [] }} giftFor={{ saleId: 5 }} onClose={() => {}} onDone={() => {}} />)
  await screen.findByRole('button', { name: 'Give as a gift' })
  await pickGlow()
  fireEvent.click(screen.getByTestId('use-product'))
  await waitFor(() => expect(sent).toHaveLength(1))
  expect(sent[0]!.url).toBe('/api/review/11/resolve')
})

test('a picker with no giftFor has no 🎁 button', async () => {
  mount(<ProductPicker target={{ sale, buyer: 'buyer_one', showDate: '2026-11-07', reviewId: 11, similar: [] }} onClose={() => {}} onDone={() => {}} />)
  await screen.findByRole('combobox')
  expect(screen.queryByRole('button', { name: 'Give as a gift' })).toBeNull()
})

test('changing a product with the 🎁 button on adds a gift and leaves the sale alone', async () => {
  const sent = mount(<ChangeProduct sale={sale} buyer="buyer_one" showDate="2026-11-07" onClose={() => {}} onDone={done} />)
  fireEvent.click(await screen.findByRole('button', { name: 'Give as a gift' }))
  await pickGlow()
  fireEvent.click(screen.getByTestId('change-product-save'))
  await waitFor(() => expect(sent).toHaveLength(1))
  expect(sent[0]!.url).toBe('/api/orders/sales/5/gift-items')
  expect(sent[0]!.method).toBe('POST')
  expect(done).toHaveBeenCalledWith(expect.stringContaining('Glow serum added as a gift for buyer_one'))
})

const done = vi.fn()
