import type { QueryClient } from '@tanstack/react-query'

/** Everything a sale, order or stock change can alter. Match is on the first key segment, so every show / order id is covered. */
const SALES_KEYS = new Set([
  'shows', 'show', 'show-dashboard', 'show-score', 'show-scores', 'sales', 'orders', 'order', 'buyer', 'buyers', 'pick-list', 'order-slips', 'shipping',
  'whatnot-orders', 'review', 'giveaways', 'shelves', 'inventory', 'inventory-activity', 'movements', 'products', 'dashboard',
  'nav-counts', 'events', 'messages', 'whatnot-catalog', 'whatnot-ledger', 'whatnot-shows', 'audit', 'buyer-flags',
])

/**
 * Refetch the pages a sales / orders / stock action can change, and nothing else (not the team,
 * devices, settings…). `except`: keys the action has just written itself (setQueryData).
 */
export function invalidateSales(qc: QueryClient, except: string[] = []) {
  return qc.invalidateQueries({
    predicate: (q) => SALES_KEYS.has(String(q.queryKey[0])) && !except.includes(String(q.queryKey[0])),
  })
}

/** A show's own mode / details changed. */
export function invalidateShow(qc: QueryClient) {
  const keys = new Set(['shows', 'show', 'show-dashboard', 'sales', 'dashboard', 'nav-counts'])
  return qc.invalidateQueries({ predicate: (q) => keys.has(String(q.queryKey[0])) })
}

/**
 * The shop's shelves changed. Every show on now uses them, so a show page's "no shelves" note,
 * Review's suggested products and the copy dialog's sources move; the shop's own read was just
 * written by the save (setQueryData).
 */
export function invalidateShelves(qc: QueryClient) {
  const keys = new Set(['show', 'review'])
  return qc.invalidateQueries({ predicate: (q) => keys.has(String(q.queryKey[0])) || (q.queryKey[0] === 'shelves' && q.queryKey[1] !== 'shop') })
}

/**
 * A show's winnings changed while its page was open (`useShowPulse`): the page's own reads for
 * that show, and nothing else. Never the pulse itself, never another show's keys.
 */
export function invalidateShowPage(qc: QueryClient, showId: string) {
  const keys = new Set(['show', 'show-dashboard', 'show-score', 'sales', 'events'])
  return qc.invalidateQueries({ predicate: (q) => keys.has(String(q.queryKey[0])) && q.queryKey[1] === showId })
}
