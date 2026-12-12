import { money, type BoardTab, type BuyerTier, type OrderStatus, type Role, type Sale, type SaleMode, type SaleStatus, type WhatnotSales } from './api'
import { plural } from './format'

/**
 * The words the shop reads for the server's codes. A page never prints a raw
 * code (`payment_failed`, `quick_hit`, a role value): it goes through one of
 * these, and an unknown code reads as a neutral word, not as itself.
 */

/** The licence the shop accepts: LICENSE.md at the repo root. The web build serves that file at
 *  the site root, and /license shows it as a page people can read (pages/LicenceTerms.tsx). */
export const LICENCE_TITLE = 'Sales Ops License and Data Terms'
export const LICENCE_URL = '/license'
export const LICENCE_FILE_URL = '/LICENSE.md'
/** The words of the box ticked at sign-up and the banner's button: the same promise in both. */
export const LICENCE_ACCEPT_LEAD = 'I have read and accept the'
export const LICENCE_ACCEPT = `${LICENCE_ACCEPT_LEAD} ${LICENCE_TITLE}`

export const ROLE_LABEL: Record<Role, string> = {
  owner: 'Owner',
  manager: 'Manager',
  fulfillment: 'Fulfillment',
  viewer: 'Viewer',
}
export const roleLabel = (r: string | undefined | null): string => ROLE_LABEL[r as Role] ?? 'Team member'

/** How a show sells (api/app/services/sale_mode.py). */
export const SALE_MODE_LABEL: Record<SaleMode, string> = {
  winners_pick: 'Winners pick in chat',
  listing: 'One product per listing',
}
export const saleModeLabel = (m: string | undefined | null): string => SALE_MODE_LABEL[m as SaleMode] ?? 'Another way'
const SALE_MODE_HELP: Record<SaleMode, string> = {
  winners_pick: 'The winner types a shelf spot in chat, like A5, to say which product they want.',
  listing: 'Each listing is one product. The product comes from the listing, not from the chat.',
}
export const saleModeHelp = (m: string | undefined | null): string => SALE_MODE_HELP[m as SaleMode] ?? ''

export const SALE_STATUS_LABEL: Record<SaleStatus, string> = {
  detected: 'needs a decision',
  reserved: 'reserved',
  paid: 'paid',
  cancelled: 'cancelled',
  payment_failed: 'payment declined',
  fulfilled: 'shipped',
}
/** Whatnot refunded a win and nobody has answered it in Review yet: the mark on rows and slips. */
export const REFUNDED_LABEL = 'Refunded'
/** Said beside the mark, wherever there is room: why the box is held. */
export const REFUNDED_NOTE = 'Whatnot refunded this: do not pack it until someone checks in Review'
export const saleStatusLabel = (s: string): string => SALE_STATUS_LABEL[s as SaleStatus] ?? 'other'
/** A win paid on Whatnot on a listing the shop marked "Not one of ours", its question ignored. */
export const NOT_OURS_LABEL = 'Paid on Whatnot · not one of our products'
/** A sale's state in words: as its status says, or settled with no product (`notOurs`). */
/** A win that left in its buyer's parcel before anyone named its product. */
export const LEFT_UNNAMED_LABEL = 'Shipped with no product named · fix the count in Inventory'
/** A card declined at the win and paid in a later Whatnot order (`paidOnRetry`): the win stands
 * as the payment's own sale, so this one is history, not a declined payment. */
export const PAID_ON_RETRY_LABEL = 'declined, then paid on a retry'
/** Review: why "They paid after all" is not offered for such a decline. */
export const PAID_ON_RETRY_WORDS = 'The buyer paid for this win in a later order on Whatnot, which is already its own sale here. Nothing is left to chase: keep this one declined.'
/** A sale's state in words: as its status says, or settled with no product (`leftUnnamed`,
 * `notOurs`), or a declined attempt whose win was paid on a retry (`paidOnRetry`). */
export const saleLabel = (s: { status: string; notOurs?: boolean | null; leftUnnamed?: boolean | null; paidOnRetry?: number | null }): string =>
  s.leftUnnamed ? LEFT_UNNAMED_LABEL : s.notOurs ? NOT_OURS_LABEL : s.status === 'payment_failed' && s.paidOnRetry ? PAID_ON_RETRY_LABEL : saleStatusLabel(s.status)

/** Orders: `paid` means every item is paid, so the order is ready to pick. */
export const ORDER_STATUS_LABEL: Record<OrderStatus, string> = {
  open: 'Needs review',
  paid: 'Ready to pick',
  picking: 'Picking',
  packed: 'Packed',
  shipped: 'Shipped',
  cancelled: 'Cancelled',
}
/** The one verb that moves an order on from where it is. */
export const ORDER_NEXT_STEP: Partial<Record<OrderStatus, { label: string; to: OrderStatus }>> = {
  paid: { label: 'Start picking', to: 'picking' },
  picking: { label: 'Mark packed', to: 'packed' },
  packed: { label: 'Mark shipped', to: 'shipped' },
}
/** The one step back a person may take (the API allows no other). */
export const ORDER_STEP_BACK: Partial<Record<OrderStatus, { label: string; to: OrderStatus }>> = {
  picking: { label: 'Back to Ready to pick', to: 'paid' },
  packed: { label: 'Back to Picking', to: 'picking' },
}
export const orderStatusLabel = (s: string): string => ORDER_STATUS_LABEL[s as OrderStatus] ?? 'other'

/** "lot #520" for a sale whose title carries Whatnot's lot number, else the chat line it came from. */
export const lotText = (s: Pick<Sale, 'lot' | 'seq'>) => (s.lot != null ? `lot #${s.lot}` : s.seq ? `line ${s.seq}` : 'this lot')

/** Lot types read from the listing title (api `rules.AUCTION_TYPES` / `LOT_LABELS`). */
const LOT_LABEL: Record<string, string> = { red: 'Red', mega: 'Mega', ultra: 'Ultra', bundle: 'Bundle', quick_hit: 'Quick Hit' }
export const lotLabel = (t: string | null | undefined): string => (t ? (LOT_LABEL[t] ?? '') : '')

/** What the stock-sheet import will do with a row. */
const IMPORT_ACTION: Record<string, string> = { create: 'new', set: 'update', unchanged: 'unchanged', skip: 'skip' }
export const importActionLabel = (a: string): string => IMPORT_ACTION[a] ?? 'skip'

/** What matching the payment file will do with a row. */
const RECONCILE_ACTION: Record<string, string> = {
  mark_paid: 'mark paid',
  cancel: 'cancel',
  decline: 'payment declined',
  unchanged: 'unchanged',
  unmatched: 'no matching sale',
  skip: 'skip',
  none: 'unchanged',
  uncovered: 'not in the file',
}
export const reconcileActionLabel = (a: string): string => RECONCILE_ACTION[a] ?? 'unchanged'

/** "3 update · 1 new" from a plan's {code: count} summary, in words. */
export const summaryWords = (summary: Record<string, number>, label: (code: string) => string): string =>
  Object.entries(summary)
    .filter(([, n]) => n)
    .map(([k, n]) => `${n} ${label(k)}`)
    .join(' · ')

/** Where a review item came from. */
export const reviewSourceLabel = (s: string): string => (s === 'ai' ? 'AI suggestion' : 'from the chat')

/** Why the Whatnot connection is not working, in the shop's words. */
const WHATNOT_PROBLEM: Record<string, string> = {
  token_rejected: 'Whatnot no longer accepts the access token. The account owner needs to make a new one in Seller Hub.',
  no_permission: 'The access token is missing a permission. The account owner can add it to the token in Seller Hub.',
  wrong_account: 'The access token belongs to a different Whatnot account than this shop. The account owner needs to make a new one for the right account in Seller Hub.',
  unreachable: 'Whatnot could not be reached the last time we tried.',
  token_missing: 'The server has no working access token for this Whatnot account. Ask your developer to add it.',
}
/** A recording of a show on another Whatnot account than the one Sales Ops reads. */
export const otherAccountWords = (connected: string | null | undefined): string =>
  `This recording is of a show on another Whatnot account${connected ? ` than @${connected}` : ''}, the one Sales Ops reads. Its sales and payments cannot come from Whatnot's orders here. Connect the account the shop goes live on.`

export const otherAccountCount = (n: number, connected: string | null | undefined): string =>
  `${n} recent recording${n === 1 ? ' is' : 's are'} of shows on another Whatnot account than the one Sales Ops reads${connected ? ` (@${connected})` : ''}. Connect the account the shop goes live on.`

/** How a sale was bought, when it was not an auction win. */
export const SALE_TYPE_LABEL: Record<string, string> = { buy_it_now: 'Buy it now' }
export const saleTypeLabel = (t: string | null | undefined): string => (t ? SALE_TYPE_LABEL[t] ?? '' : '')

export const whatnotProblemLabel = (p: string): string => WHATNOT_PROBLEM[p] ?? 'Something is wrong with the connection.'

/** "12 minutes", "3 hours": how long something has been so, for a sentence. */
export const minutesWords = (m: number): string => (m < 90 ? `${Math.max(1, m)} ${m === 1 ? 'minute' : 'minutes'}` : `${Math.round(m / 60)} hours`)

/** What to tell people when reading Whatnot has gone quiet. `manager`: the person may open Settings → Whatnot. */
export const whatnotNoticeWords = (code: string, minutes: number, manager: boolean): { title: string; detail: string } => {
  const who = manager ? 'Settings → Whatnot shows what last worked.' : 'Tell a manager before packing from the slips.'
  if (code === 'reads_failing') {
    return {
      title: 'Sales Ops cannot read Whatnot right now.',
      detail: `It has not worked for ${minutesWords(minutes)}. Orders and shipments here may be out of date; it keeps trying by itself. ${who}`,
    }
  }
  return {
    title: "Whatnot's newest orders have not reached Sales Ops yet.",
    detail: `Orders from the last ${minutesWords(minutes)} or so may be missing from the lists and slips. ${who}`,
  }
}

/** One line for a live show nobody is recording well. */
export const liveGapWords = (code: string, minutes: number): string => {
  if (code === 'no_recording') return 'No laptop is recording the chat. Open Chat Scraper on the laptop, on the show’s page, so wins, gifts and picks are captured.'
  if (code === 'no_chat') return `No chat has come in from the laptop for ${minutesWords(minutes)}. Check it is awake, online and still on the show’s page.`
  if (code === 'late_recording') return `The laptop started recording ${minutesWords(minutes)} after the show went live, so the chat before that was not captured.`
  return 'The laptop recording needs a look.'
}

/** What each kind of reading from Whatnot is called. */
const WHATNOT_SYNC: Record<string, string> = {
  shows: 'Shows',
  orders: 'Orders and payments',
  open_orders: 'Orders Whatnot had not settled',
  orders_backfill: 'Orders from earlier days',
  shipments: 'Shipments and tracking',
  catalog: 'Products and stock',
  analytics: 'Show results',
  ledger: 'Fees and payouts',
}
export const whatnotSyncLabel = (r: string): string => WHATNOT_SYNC[r] ?? 'Other'

/** A show's state on Whatnot. */
const WHATNOT_SHOW_STATUS: Record<string, string> = { scheduled: 'Scheduled', live: 'Live', stopped: 'Paused', ended: 'Ended', cancelled: 'Cancelled' }
export const whatnotShowStatusLabel = (s: string): string => WHATNOT_SHOW_STATUS[s] ?? 'Other'

/** Why the app treats a show as over when Whatnot gave no end time. */
const ASSUMED_END: Record<string, string> = {
  time: 'treated as over: 12 hours have passed since it began and Whatnot gave no end time',
  laptop: 'treated as over: the show laptop saw Whatnot move on to another channel',
}
export const assumedEndLabel = (by: string): string => ASSUMED_END[by] ?? 'treated as over'

/** What Whatnot says about an order's payment. */
const WHATNOT_PAYMENT: Record<string, string> = { paid: 'paid', pending: 'payment pending', void: 'cancelled', failed: 'payment failed' }
export const whatnotPaymentLabel = (s: string): string => WHATNOT_PAYMENT[s] ?? 'other'

/** What applying Whatnot's order does to the app's sale. */
const WHATNOT_ORDER_ACTION: Record<string, string> = {
  unchanged: 'nothing to change',
  mark_paid: 'mark the sale paid',
  cancel: 'cancel the sale',
  decline: 'mark the payment declined',
  record: 'record the sale',
  recorded: 'sale recorded',
  reopen: 'wait for its product again',
  unmatched: 'send to Review',
  skip: 'left alone',
  uncovered: 'with no order on Whatnot',
}
export const whatnotOrderActionLabel = (a: string): string => WHATNOT_ORDER_ACTION[a] ?? 'left alone'

/** The same actions once applied, in the past tense ("2 marked paid · 1 sale recorded"). */
const WHATNOT_APPLIED: Record<string, string> = {
  mark_paid: 'marked paid',
  cancel: 'cancelled',
  decline: 'payment declined',
  recorded: 'newly recorded',
  reopen: 'waiting for a product again',
  gave_way: 'cancelled, the auction went to another win',
  unmatched: 'sent to Review',
  uncovered: 'with no order on Whatnot, sent to Review',
  duplicates_answered: 'questions about a win seen twice answered by Whatnot\'s orders',
}
export const whatnotAppliedLabel = (a: string): string => WHATNOT_APPLIED[a] ?? 'left alone'

/** Where a buyer's shipping stands for a show. One label per Whatnot package is the rule. */
const SHIPPING_STATE: Record<string, string> = {
  none: 'Not in a package on Whatnot yet',
  // The show was read in full and Whatnot still has no parcel for a paid item: made in Seller Hub, never by the app.
  no_parcel: 'No parcel on Whatnot',
  wait: 'Bundle still open: the show is live',
  shared: 'Bundle still filling: this buyer is in another show that is live now',
  reading: "Waiting for the show's final list from Whatnot",
  ready: 'Ready for its label',
  second: 'More than one package: each has its own label',
  hold: 'On hold',
  pickup: 'Pickup: no label needed',
  other: 'Check this package in Seller Hub',
  labelled: 'Label ready',
  shipped: 'With the carrier',
  failed: 'Delivery failed',
}
export const shippingStateLabel = (s: string): string => SHIPPING_STATE[s] ?? 'Other'
/**
 * What to do for a buyer Whatnot has no parcel that ships for: `unplaced` of their `items` are in none (none at all, or only one
 * Whatnot cancelled), `inCancelled` of those only in a cancelled one. All of them: "this buyer". Whatnot cancels a parcel whose
 * tracking got stuck too, and that one may have left: so a cancelled parcel is never "missing", it is checked first.
 */
export const noParcelWords = (unplaced: number, items: number, inCancelled = 0): string => {
  const who = (n: number) => (n > 0 && n < items ? `${n} of this buyer's items` : 'this buyer')
  if (inCancelled <= 0) return `Whatnot has no parcel for ${who(unplaced)} yet. Create it in Seller Hub, then press Read again from Whatnot.`
  const none = unplaced - inCancelled
  return (
    `Whatnot cancelled the parcel for ${who(inCancelled)} and made no other` +
    (none > 0 ? `, and has no parcel for ${none} more ${none === 1 ? 'item' : 'items'} yet` : '') +
    '. Check that parcel in Seller Hub before packing: it may have left already. If it did not, create a new parcel there, then press Read again from Whatnot.'
  )
}
/** Whatnot cancelled this package (one of its cancelled statuses, "stuck in tracking" among them). */
export const isCancelledPackage = (s: string): boolean => s.startsWith('cancelled')
/** Of a buyer's items, the ones only in a package Whatnot cancelled (the server lists them under it). */
export const itemsInCancelled = (packages: { status: string; items: number }[]): number =>
  packages.reduce((n, p) => n + (isCancelledPackage(p.status) ? p.items : 0), 0)

/** A package's own status on Whatnot. */
const PACKAGE_STATUS: Record<string, string> = {
  created: 'No label yet',
  label_generated: 'Label ready',
  dropped_off: 'Dropped off',
  in_transit: 'In transit',
  delivered: 'Delivered',
  failed: 'Delivery failed',
}
export const packageStatusLabel = (s: string): string => PACKAGE_STATUS[s] ?? (isCancelledPackage(s) ? 'Cancelled' : 'Other')

/** Where a shipped order's parcel is: every parcel of the buyer in that show, in one phrase. */
const PARCEL_STATE: Record<string, string> = {
  nolabel: 'No label yet',
  waiting: 'Waiting for the carrier',
  late: 'Not with the carrier yet',
  moving: 'On its way',
  delivered: 'Delivered',
  failed: 'Delivery failed',
}
export const parcelStateLabel = (s: string): string => PARCEL_STATE[s] ?? 'Check it on Whatnot'

/** What Whatnot wants done before a package ships. */
const PACKAGE_HOLD: Record<string, string> = {
  order_pending_cancellation: 'Do not pack: a cancellation is pending',
  package_review_required: 'Whatnot wants this package reviewed',
  country_of_origin_required: 'Country of origin is needed',
  itn_required: 'An export number is needed',
}
export const packageHoldLabel = (h: string): string => PACKAGE_HOLD[h] ?? 'Whatnot needs something done first'

/** Why Whatnot did not make a label when asked. */
const LABEL_PROBLEM: Record<string, string> = {
  needs_verification: 'Whatnot needs the seller to finish verification before it makes labels',
  no_permission: 'The access token may not make labels yet. The account owner can add that permission in Seller Hub',
  not_now: 'Whatnot cannot make this label right now. Open the package in Seller Hub to see why',
  unknown: 'Whatnot did not confirm it took the request. Check the package in Seller Hub before asking again',
}
export const labelProblemLabel = (p: string): string => LABEL_PROBLEM[p] ?? LABEL_PROBLEM.unknown!

/** The kinds of line in Whatnot's financial ledger. */
const LEDGER_KIND: Record<string, string> = {
  ORDER_EARNINGS: 'Order earnings',
  SHIPPING_CHARGE: 'Shipping charged to the shop',
  CARRIER_ADJUSTMENT: 'Carrier adjustments',
  CARRIER_ADJUSTMENT_REFUND: 'Carrier adjustments refunded',
  ORDER_REFUND: 'Refunds',
  ORDER_REFUND_SHIPPING_COSTS: 'Shipping on refunded orders',
  APPEALED_ORDER_REFUND: 'Refunds won back on appeal',
  APPEALED_ORDER_REFUND_SHIPPING_COSTS: 'Shipping won back on appeal',
  TIP: 'Tips',
}
export const ledgerKindLabel = (k: string): string => LEDGER_KIND[k] ?? 'Other'

/** The fees Whatnot lists on an order's earnings. */
const LEDGER_FEE: Record<string, string> = {
  commission: 'Commission',
  commission_tax: 'Tax on commission',
  processing_fee: 'Payment processing',
  processing_fee_tax: 'Tax on processing',
  seller_shipping: 'Shipping paid by the shop',
  coupon: 'Coupons',
}
export const ledgerFeeLabel = (f: string): string => LEDGER_FEE[f] ?? 'Other'

/** Why a show's results from Whatnot are not there (yet). */
const RESULTS_STATUS: Record<string, string> = {
  PENDING: 'Whatnot is still working out this show’s results. They usually arrive within a few hours of the show.',
  NOT_ENDED: 'Whatnot works out a show’s results after it ends.',
  WILL_NOT_BE_CALCULATED: 'Whatnot does not work out results for this show (cancelled, private or a rehearsal).',
}
export const resultsStatusLabel = (s: string | null): string => (s ? (RESULTS_STATUS[s] ?? 'Whatnot has no results for this show yet.') : 'Whatnot’s results for this show have not been read yet.')

const BUYER_FLAG: Record<string, string> = { vip: 'VIP', watch: 'Watch list' }
export const buyerFlagLabel = (f: string | null | undefined): string => (f ? (BUYER_FLAG[f] ?? 'Flagged') : 'No flag')

/** How a listing came to be linked. */
export const listingLinkLabel = (l: string | null): string => (l === 'code' ? 'matched by its code' : l === 'person' ? 'linked by the team' : l === 'off' ? 'not one of ours' : 'not linked yet')

/** What the pick worker found for a win, in words (services/picks.py). */
const PICK_HELD: Record<string, string> = {
  off: 'Assigning picks by themselves is switched off, so confirm it here.',
  unconfirmed: 'Not assigned by itself: Whatnot has not confirmed this win as paid.',
  clock: "Not assigned by itself: the laptop's clock could not be checked for this show.",
  doubt: 'Not assigned by itself: this sale has an open question.',
  near: "Not assigned by itself: it was typed within half a minute before this winner's next win, so it may be for that one.",
  unclear: 'Not assigned by itself: this winner typed more spots than can be matched to their wins.',
  colour: 'Not assigned by itself: this product comes in several colours and the winner did not say which one. Pick the colour.',
}
export function pickWords(pick: { state: string; spot?: string; spots?: string[]; name?: string; held?: string[]; extra?: { spot: string; name: string }[]; allowed?: number }): string {
  switch (pick.state) {
    case 'product': {
      // A win that may hold several products ("two for one") lists every spot and product.
      const all = [{ spot: pick.spot ?? '', name: pick.name ?? '' }, ...(pick.extra ?? [])]
      const typed = `Typed ${all.map((p) => p.spot).join(' and ')} in chat: ${all.map((p) => p.name).join(' + ')}.`
      const held = (pick.held ?? []).map((h) => (h === 'short' ? `Not assigned by itself: this win may hold ${pick.allowed ?? 2} products and the winner picked ${all.length}.` : (PICK_HELD[h] ?? '')))
      return [typed, ...held].filter(Boolean).join(' ')
    }
    case 'unknown_code':
      return `Typed ${pick.spot}. No product is on ${pick.spot} for this show.`
    case 'several':
      return `Typed ${(pick.spots ?? []).join(' and ')}: more spots than this win takes, so none was chosen.`
    case 'unread':
      return "This show's picks could not be read: a laptop's clock was out. Read the chat."
    case 'no_layout':
      return 'This show has no shelf layout, so no pick could be read.'
    case 'not_recorded':
      return 'No laptop was recording the chat yet when this lot was won, so nobody can tell whether the winner picked. Read the chat on Whatnot or ask the winner.'
    default:
      return 'Did not pick: no shelf spot from this winner before the show ended.'
  }
}

/** The pick worker's finding in a few words, for a list row (the pick list's "Winner's pick"). */
export function pickStateWords(state: string): string {
  switch (state) {
    case 'none':
      return 'did not pick'
    case 'unknown_code':
      return 'typed a spot with no product'
    case 'several':
      return 'typed several spots'
    case 'unread':
    case 'no_layout':
      return 'picks not read'
    case 'not_recorded':
      return 'chat not recorded'
    default:
      return 'see Review'
  }
}

/** What an order's unnamed items are waiting for. In a winner's-pick show that is the winner:
 * "waiting for pick" until the show is over, "did not pick" once the worker has looked. */
export function unknownWords(unk: { saleMode?: string | null; review?: { pick?: string | null } | null }[]): string {
  const n = unk.length
  if (unk.every((s) => s.review?.pick === 'none')) return n === 1 ? 'did not pick' : `${n} did not pick`
  // The chat was not recorded when they won: nobody can say whether they picked.
  if (unk.every((s) => s.review?.pick === 'not_recorded')) return n === 1 ? 'chat not recorded' : `${n} with no chat recorded`
  if (unk.every((s) => s.saleMode === 'winners_pick' && !s.review?.pick)) return n === 1 ? 'waiting for pick' : `${n} waiting for pick`
  // Where each listing is one product, an unnamed win is a listing nobody has linked to a product yet.
  if (unk.every((s) => s.saleMode === 'listing')) return n === 1 ? 'listing not linked' : `${n} listings not linked`
  return n === 1 ? 'item not recognised' : `${n} items not recognised`
}

/**
 * What lies between the dashboard's Sales and Whatnot's own "Gross Sales" (before discounts and
 * cancellations), in words; '' when nothing does. The parts always add up to the gross: a
 * cancelled order is said at the price it had before its own discount. Declined payments are
 * never said (Javier's call 2026-11-14).
 */
export function salesLineUpWords(s: Pick<WhatnotSales, 'paidCents' | 'grossCents' | 'discountCents' | 'cancelledCents' | 'cancelledDiscountCents' | 'cancelledOrders'>): string {
  const parts: string[] = []
  if (s.discountCents > 0) parts.push(`${money(s.discountCents)} in discounts`)
  if (s.cancelledOrders > 0) parts.push(`${money(s.cancelledCents + s.cancelledDiscountCents)} from ${plural(s.cancelledOrders, 'cancelled order', 'cancelled orders')}`)
  return parts.length ? `Before discounts and cancellations: ${money(s.grossCents)} (Sales plus ${parts.join(' and ')}).` : ''
}

/**
 * The shipping buyers paid on the dashboard's paid orders, and Sales with it: the figure
 * Whatnot's own screens read (item prices plus shipping; no tax). Sales itself stays the item
 * prices. '' when there is no shipping to say (or a server that does not say it).
 */
export function salesShippingWords(s: Pick<WhatnotSales, 'shippingCents' | 'withShippingCents'>): string {
  if (!s.shippingCents || s.withShippingCents == null) return ''
  return `Shipping buyers paid ${money(s.shippingCents)} · Sales with shipping ${money(s.withShippingCents)}`
}

/** The Orders page's tabs (`order_board`), in the order work moves through them. */
export const BOARD_TAB_LABEL: Record<BoardTab, string> = {
  review: 'Need review',
  pack: 'Ready to pack',
  shipped: 'Shipped',
}
/** The badge beside a buyer's name: how much and how often they buy, both (`buyers.TIERS`). */
export const TIER_LABEL: Record<BuyerTier, string> = {
  gold: 'Gold buyer: among the shop’s biggest and most regular',
  silver: 'Silver buyer: buys often and spends well',
  copper: 'Copper buyer: has come back and bought again',
}

/** A big buyer's slips are cut into boxes: the slip title says which box this one is. */
export const boxWords = (n: number, of: number) => `Box ${n} of ${of}`

/** Gifts with a win: a real product taken from stock, free (api/app/services/sale_gifts.py). */
export const GIFT_EMOJI = '🎁'
export const GIFT_TOGGLE_LABEL = 'Give as a gift'
export const GIFT_TAKE_OFF = 'Take the gift off'
/** Shown beside a gift whose win's card was declined: it stays set aside for 30 days. */
export const GIFT_HELD_NOTE = 'held while the card is declined'
/** What the dialogs say after a gift is given: the packer is told when picking had begun. */
export const giftGivenWords = (product: string, buyer: string, picked: boolean): string =>
  `${GIFT_EMOJI} ${product} added as a gift for ${buyer}.${picked ? ' Picking had begun: add it to the package.' : ''}`
export const giftTakenOffWords = (product: string, buyer: string): string => `${GIFT_EMOJI} ${product} is off ${buyer}'s order and back in stock.`
