import { api } from './api'

/** A fresh id for one attempt: sent with the request, so a double click or a retry gives one gift. */
export const newRequestId = (): string => (typeof crypto !== 'undefined' && 'randomUUID' in crypto ? crypto.randomUUID() : `r${Date.now()}${Math.random().toString(36).slice(2)}`)

/** Give the buyer of `saleId` one unit of a product as a gift. */
export function giveGift(saleId: number, skuId: number, requestId: string) {
  return api<{ giftId: number; picked: boolean }>('POST', `/api/orders/sales/${saleId}/gift-items`, { skuId, requestId })
}

/** Take a gift off a sale: its unit goes back on the shelf. */
export function takeGiftOff(saleId: number, giftId: number) {
  return api<{ changed: boolean }>('DELETE', `/api/orders/sales/${saleId}/gift-items/${giftId}`)
}
