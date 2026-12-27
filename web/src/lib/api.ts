export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public body?: unknown,
  ) {
    super(message)
  }
}

const CSRF_ERROR = 'missing or invalid CSRF token'

let csrf: Promise<string> | null = null
/** The server keeps this page's CSRF token in its signed session cookie and hands it out
 *  once (`/api/auth/csrf`); every write echoes it in a header. Kept in memory only. */
function ensureCsrf(): Promise<string> {
  csrf ??= fetch('/api/auth/csrf', { credentials: 'same-origin' })
    .then((r) => r.json() as Promise<{ token?: string }>)
    .then((j) => j.token ?? '')
    .catch((e: unknown) => {
      csrf = null
      throw e
    })
  return csrf
}

export async function api<T>(method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE', path: string, body?: unknown): Promise<T> {
  const send = async () => {
    const headers: Record<string, string> = { Accept: 'application/json' }
    if (body !== undefined) headers['Content-Type'] = 'application/json'
    if (method !== 'GET') headers['X-CSRF-Token'] = await ensureCsrf()
    return fetch(path, {
      method,
      headers,
      credentials: 'same-origin',
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  }
  let res = await send()
  if (res.status === 403 && method !== 'GET' && (await res.clone().text()).includes(CSRF_ERROR)) {
    // The session cookie expired or was replaced since the token was fetched: once more.
    csrf = null
    res = await send()
  }
  if (res.status === 204) return undefined as T
  const text = await res.text()
  let json: unknown = undefined
  try {
    json = text ? JSON.parse(text) : undefined
  } catch {
    /* not JSON */
  }
  if (!res.ok) {
    const msg = (json as { error?: string } | undefined)?.error ?? `${res.status} ${res.statusText}`
    throw new ApiError(res.status, msg, json)
  }
  return json as T
}

export const apiGet = <T>(path: string) => api<T>('GET', path)

/**
 * A write that answers with a file (a PDF) instead of JSON: the same CSRF handling as `api`,
 * and the response headers, which carry what the file holds.
 */
export async function apiFile(path: string, body: unknown = {}): Promise<{ blob: Blob; headers: Headers }> {
  const send = async () =>
    fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': await ensureCsrf() },
      credentials: 'same-origin',
      body: JSON.stringify(body),
    })
  let res = await send()
  if (res.status === 403 && (await res.clone().text()).includes(CSRF_ERROR)) {
    csrf = null
    res = await send()
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`
    try {
      msg = ((await res.json()) as { error?: string }).error ?? msg
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, msg)
  }
  return { blob: await res.blob(), headers: res.headers }
}

export type Health = { status: 'ok' | 'degraded'; db: boolean }
export const getHealth = () => apiGet<Health>('/api/health')

// ---------- types mirrored from api/app/serializers.py ----------
export type Role = 'owner' | 'manager' | 'fulfillment' | 'viewer'
export interface User {
  id: number
  email: string
  name: string
  role: Role
  disabled: boolean
  /** The shop's admin (ADMIN_EMAIL) or the support account (IT_SUPPORT): always an owner, cannot be demoted or disabled. */
  isAdmin?: boolean
  createdAt: string
  lastLoginAt: string | null
  /** What they may do: their role's permissions with what the owner set for them. */
  permissions?: string[]
  /** What the owner turned on (true) or off (false) for this one person. */
  customPermissions?: Record<string, boolean>
}
/** How winners get their product: they pick in chat, or the listing is the product. */
export type SaleMode = 'winners_pick' | 'listing'
export interface Organization {
  id: number
  name: string
  slug: string
  hostUsername: string | null
  /** How the shop usually sells. A new show starts this way; a show can differ. */
  saleMode?: SaleMode
  /** Whether a winner's shelf spot names the product by itself ten minutes after the show ends. */
  autoPick?: boolean
  /** Whatnot names, besides the host, whose chat lines may set an offer on a lot ("#45 bogo"). */
  trustedMods?: string[]
  /** False when the shop's shows need no laptop: one product per listing, and Whatnot's orders are applied as they arrive. */
  laptopNeeded?: boolean
}
/** One colour of a product that comes in several (each colour is a SKU with its own stock). */
export interface ColourOption {
  skuId: number
  colour: string
  name: string
  product: string
}
/** What the pick worker found for a win still waiting for its product, once the show was over. */
export interface PickFound {
  state: 'product' | 'none' | 'unknown_code' | 'several' | 'unread' | 'no_layout' | 'not_recorded'
  spot?: string
  spots?: string[]
  skuId?: number
  name?: string
  /** A win that may hold several products ("two for one"): the winner's other picks, and how many it may hold. */
  extra?: { spot: string; skuId: number; name: string; colours?: ColourOption[]; colourOpen?: boolean }[]
  allowed?: number
  /** The product comes in several colours; `colourOpen` when the winner named none of them. */
  colours?: ColourOption[]
  colourOpen?: boolean
  /** Why a product the winner picked was not assigned by itself. */
  held?: ('off' | 'unconfirmed' | 'clock' | 'doubt' | 'near' | 'unclear' | 'short' | 'colour')[]
}
/** The licence in force and whether to ask this person to accept it (only the shop's owner). */
export interface LicenceStatus {
  version: string
  needed: boolean
}
export interface Me {
  user: User
  organization: Organization
  permissions: string[]
  licence?: LicenceStatus
}
export interface Invite {
  id: number
  email: string
  role: Role
  invitedBy: string | null
  expiresAt: string
  pending: boolean
}
export interface Device {
  id: number
  name: string
  keyPrefix: string
  createdAt: string
  lastSeenAt: string | null
  revoked: boolean
  /** Chat Scraper version it last called in with; null before 1.5.0 or before its first call */
  extensionVersion: string | null
  /** Who made its key (the key stops when they lose access); null when that was not recorded */
  createdBy: string | null
  /** Its maker is disabled or may no longer manage laptops, yet the key (made before that was enforced) still works unless revoked */
  makerLostAccess: boolean
}
/** One activity-log line, already in words: the server never sends action codes or raw details. */
export interface AuditEntry {
  id: number
  at: string
  who: string
  summary: string
}
export interface Show {
  id: number
  key: string
  date: string
  startedAt: string
  updatedAt: string
  sourceUrl: string | null
  messageCount: number
  /** The show's title on Whatnot, once the recording is matched to it. */
  title?: string | null
  /** false: no laptop recorded it; the app made the show from Whatnot's own record. */
  recorded?: boolean
  /** How this show sells, and whether that was chosen for it (false: the shop's usual way). */
  saleMode?: SaleMode
  saleModeSet?: boolean
  /** GET /api/shows only: every sale on the show, whatever its status. */
  saleCount?: number
  /** GET /api/shows only: no chat and no sale, and started over 12 hours ago (the list hides it). */
  empty?: boolean
}
export interface ChatMessage {
  id: number
  seq: number
  username: string
  body: string
  rawText: string
  capturedAt: string
}

// ---------- inventory (Phase 4) ----------
export interface Alias {
  id: number
  alias: string
}
export interface Sku {
  id: number
  productId: number
  code: string
  name: string
  priceCents: number | null
  /** One unit's weight in ounces (to 0.01 oz); null until someone weighs it. */
  weightOz: number | null
  onHand: number
  reserved: number
  available: number
  /** How many to buy to fill sold orders; >0 only when oversold (available < 0). */
  short: number
  lowStockAt: number
  low: boolean
  active: boolean
  aliases: Alias[]
}
export interface Product {
  id: number
  name: string
  notes: string | null
  active: boolean
  skus: Sku[]
}
export interface Movement {
  id: number
  kind: 'restock' | 'adjust' | 'reserve' | 'release' | 'commit'
  quantity: number
  sourceType: string
  sourceId: string
  reason: string | null
  actor: string
  onHandAfter: number
  reservedAfter: number
  at: string
}
/** A ledger row as the Inventory page reads it: which item, and for sales which buyer and show. */
export interface Activity extends Movement {
  skuId: number
  skuCode: string
  productName: string
  sale: { buyer: string; showId: number; showDate: string } | null
}
/** /api/inventory row: the SKU plus what the table needs to decide what to do next. */
export interface StockLevel extends Sku {
  productName: string
  sold: number
  /** What Whatnot offers for this product, when a listing there is linked to it. `onWhatnot` is null when Whatnot gave no count. */
  whatnot?: { listings: number; onWhatnot: number | null; differs: boolean } | null
  lastReceivedAt: string | null
  lastCountedAt: string | null
}
export interface ReceiveResult {
  receiptId: string
  alreadyApplied: boolean
  units: number
  lines: { skuId: number; code: string; product: string; quantity: number; onHand: number; created: boolean }[]
}
export interface CountResult {
  countId: string
  changed: number
  unchanged: number
  net: number
  lines: { skuId: number; code: string; before: number; after: number; delta: number }[]
}
export interface ImportRow {
  item: string
  quantity: number
  skuCode: string | null
  action: 'create' | 'set' | 'unchanged' | 'skip'
  before: number | null
  error: string | null
}

/** A sum the server left out (the person may not see that money: services/money_view.py)
 * reads as a dash, never "$NaN" or "$0.00". */
export const money = (cents: number | null | undefined) =>
  cents == null || !Number.isFinite(cents) ? '—' : (cents / 100).toLocaleString(undefined, { style: 'currency', currency: 'USD' })

// ---------- parser / sales / review (Phase 5) ----------
export type EventKind = 'sale' | 'claim' | 'gift' | 'cancel' | 'payment_failed' | 'no_pick' | 'listing' | 'chatter'
export type SaleStatus = 'detected' | 'reserved' | 'paid' | 'cancelled' | 'payment_failed' | 'fulfilled'
export interface ParsedEvent {
  id: number
  messageId: number
  seq: number
  kind: EventKind
  buyer: string
  item: string
  quantity: number
  priceCents: number | null
  auctionType: string
  rule: string
  confidence: number
  rawText: string
  capturedAt: string
}
export interface Sale {
  id: number
  showId: number
  showDate: string
  buyer: string
  sku: { id: number; code: string; name: string; productName: string } | null
  /** Every product of the sale with its part of the price, where the server sent them (the
   * orders pages). One entry for almost every sale; more for a "two for one". */
  products?: SaleProduct[] | null
  /** How many products a person allowed on this win (null: one, or the show's offers). */
  productsAllowed?: number | null
  /** A win waiting for its product: the Whatnot listing its order was for, when the app holds it. */
  listing?: { title: string; options: string; linked: boolean; off: boolean } | null
  item: string
  /** The listing title without Whatnot's lot number ("$1 BEAUTY PULLS" for "… #520"). */
  itemTitle?: string
  /** Whatnot's lot number from the listing title, when it has one. */
  lot?: number | null
  /** False when the title names one lot of one show ("… #520", "CHOOSE ANY…"): the server
   * never learns it as a product's name, so "remember this name" is not offered. */
  rememberName?: boolean
  /** The title says the winner chooses ("CHOOSE ANY…"): each such lot is its own product, so
   * "name it once" for the similar lots is never offered (the server refuses it too). */
  choiceTitle?: boolean
  /** How the sale's show sells. In a winner's-pick show the product a person chooses is that
   * winner's pick, so "remember this name" starts unticked. */
  saleMode?: SaleMode
  quantity: number
  priceCents: number | null
  auctionType: string
  /** 'buy_it_now' when Whatnot's order says it was bought that way, else null. */
  saleType?: string | null
  status: SaleStatus
  /** Whatnot says it is paid while its product is still to pick (the winner's pick): the sale
   * still waits here, but it is not unpaid. Null where the server did not look. */
  toPick?: boolean | null
  /** Paid on Whatnot, its listing is "Not one of ours" and a person ignored its question: it
   * stays without a product here (no stock), but it no longer holds its order back. Null
   * where the server did not look. */
  notOurs?: boolean | null
  /** Settled because it left in its buyer's parcel before its product was named. */
  leftUnnamed?: boolean | null
  /** Declined, then paid in a later Whatnot order: the sale that payment made (the win stands
   * as that one), so this one is history, never shown as a declined payment. Null where the
   * server did not look or it was not paid on a retry. */
  paidOnRetry?: number | null
  statusReason: string | null
  flagged: boolean
  /** Free gifts packed with this lot ("Gift 2" on the order slips); set by a person. */
  giftCount: number
  /** Products taken from stock and given with this win, free (never part of its price). Null where the page did not load them. */
  giftItems?: SaleGiftItem[] | null
  orderId: number | null
  /** The buyer's order status, on a show's sales list only (decides whether the product can still be changed). */
  orderStatus?: OrderStatus | null
  externalOrderId: string | null
  paidAt: string | null
  seq: number | null
  rawText: string | null
  /** "player" when the win was read from Whatnot's video player, "chat" for a chat line. */
  /** Where the win was read from: the chat, Whatnot's video player, or (no win line at all) Whatnot's own order. */
  source: 'chat' | 'player' | 'whatnot' | null
  /** When the win happened (the winning line's capture time). */
  wonAt: string | null
  /** The decision waiting on this sale in Review, when there is one (orders routes only). */
  review?: { id: number; reason: string; pick?: PickFound['state'] | null } | null
  /** What the winner said around the win; only on a show's sales list. */
  chat?: SaleChatLine[]
  createdAt: string
}
/** A product given with a win: one unit, taken from stock. */
export interface SaleGiftItem {
  id: number
  /** Set while the win's card is declined: the gift stays out of stock, held. */
  heldSince?: string | null
  sku: { id: number; code: string; name: string; productName: string }
}
export interface SaleProduct {
  /** The row to change or take off; null for a sale read as its own one product. */
  rowId: number | null
  quantity: number
  shareCents: number | null
  sku: { id: number; code: string; name: string; productName: string }
}
export interface SaleChatLine {
  seq: number
  username: string
  body: string
  capturedAt: string
  role: 'buyer' | 'host' | 'platform' | 'other'
  /** Said after the win (else in the two minutes before it). */
  after: boolean
  /** Names the lot by its number ("#73"), which is how it was tied to this win. */
  namesLot: boolean
}
export interface ReviewItem {
  id: number
  showId: number | null
  showDate: string | null
  reason: string
  summary: string
  source: string
  status: 'open' | 'resolved' | 'dismissed'
  proposal: Record<string, unknown> | null
  message: { id: number; seq: number; username: string; body: string; rawText: string; capturedAt: string } | null
  context: { seq: number; username: string; body: string }[]
  sale: Sale | null
  /** The shelf spot the winner typed in chat ("B4"), on a show with shelves laid out. */
  shelf?: { spot: string; skuId: number; name: string; colours?: ColourOption[]; colourOpen?: boolean } | null
  createdAt: string
}
/** One spot of a show's shelf layout ("B4" = shelf B, spot 4) and the product on it. */
export interface Shelf {
  spot: string
  skuId: number
  code: string
  name: string
}
export interface ParseStats {
  parsed: number
  events: Record<string, number>
  sales: Record<string, number>
  openReviews: number
  job: { id: number; status: string } | null
}

// ---------- AI supervisor (Phase 6) ----------
export interface AiStatus {
  provider: string
  enabled: boolean
  callsToday: number
  failedToday: number
  /** When the last call failed; the vendor's error text stays on the server. */
  lastFailedAt: string | null
  openProposals: number
}

// ---------- orders / fulfilment (Phase 7) ----------
export type OrderStatus = 'open' | 'paid' | 'picking' | 'packed' | 'shipped' | 'cancelled'
/** Where an order's parcel is, as Whatnot last said (labels.ts has the words). */
export type ParcelState = 'nolabel' | 'waiting' | 'late' | 'moving' | 'delivered' | 'failed' | 'other'
export interface OrderParcel {
  /** One word for the order: every parcel of the buyer in that show taken together. */
  state: ParcelState
  changedAt: string
  parcels: { status: string; carrier: string | null; tracking: string | null; changedAt: string; url: string | null }[]
}
export interface Order {
  id: number
  showId: number
  showDate: string
  buyer: string
  status: OrderStatus
  verified: boolean
  /** Wins of this order Whatnot says are paid whose product is still to pick. */
  toPick?: number
  items: number
  totalCents: number
  notes: string | null
  tracking: string | null
  /** Shipped orders only; null when Whatnot lists no parcel for the buyer, or the shop is not connected. */
  parcel?: OrderParcel | null
  pickedAt: string | null
  packedAt: string | null
  /** The packer's name or initials ("Packed by" on the paper slip); set on the first move to packed. */
  packedBy: string | null
  shippedAt: string | null
  createdAt: string
  sales: Sale[] | null
  /** Gift lines the host gave this buyer in the show (detail view only; gifts are not sales). */
  gifts: { item: string; seq: number | null }[] | null
}
/** One row of a buyer's order slip: a unit to pack, or a giveaway ("Gift"). */
export interface SlipRow {
  kind: 'sale' | 'gift'
  saleId: number | null
  /** "Quick Hit 2", "Ultra 19", "Listing", "Gift". */
  auction: string
  /** The product to pick, or "No Pick" when nobody has said which it is yet. */
  product: string
  matched: boolean
  giftCount: number
  /** The lot's price, on its first row only. */
  priceCents: number | null
  /** A further unit of the lot above: the sheet shows "-" for its price. */
  continued: boolean
  /** Whatnot's order number for the lot, when the row comes from Whatnot's Shipments read. */
  whatnotOrder: string | null
  /** False for a Whatnot lot with no win recorded in the app. */
  inApp: boolean
  /** False for an app sale Whatnot's Shipments read does not list. */
  onWhatnot: boolean
  /** Whatnot refunded this win and nobody has answered it in Review: do not pack it. */
  refunded?: boolean
  /**
   * For a "No Pick" row: what the winner (or the host, about them) said in chat after the win,
   * oldest first. With `saidMore` > 0 it is the first line, then the last ones: that many were
   * left out after the first.
   */
  said: string[]
  saidMore: number
}
export interface BuyerSlip {
  username: string
  orderId: number | null
  orderStatus: OrderStatus | null
  needsReview: boolean
  /** Whatnot refunded something of this buyer's and nobody has answered it in Review. */
  refunded?: boolean
  items: number
  gifts: number
  rows: SlipRow[]
  /** The boxes the rows are packed in: `rows.slice(from, to)`; one box for up to 4 rows. */
  boxes: { n: number; of: number; from: number; to: number }[]
  /** This buyer on Whatnot's Shipments list; null when not read yet or not listed there. */
  whatnot: { items: number | null; statuses: string[] } | null
}
export interface OrderSlips {
  showId: number
  showDate: string
  /** 'ready': only the buyers whose order is Ready to pick; 'pack': the Orders page's Ready to pack tab; null: everyone in the show. */
  only: 'ready' | 'pack' | null
  /** Buyers of the show the filter left out (in progress, shipped, in Review, gift only, or a slip that still needs a person). */
  leftOut: number
  /** How many of the show's slips are ready to pick: the order is, and nothing on the slip waits for a person. */
  ready?: number
  totals: { buyers: number; items: number; gifts: number }
  summary: { username: string; items: number; gifts: number }[]
  slips: BuyerSlip[]
  /** Whatnot's Shipments list as the scraper read it; null until it has been read. */
  whatnot: {
    readAt: string
    shipments: number
    /** Lots read (0 from an older scraper that sent shipments only). */
    lots: number
    lotsNotInApp: number
    salesNotOnWhatnot: number
    missingHere: string[]
    notOnWhatnot: string[]
  } | null
  /** The shop is connected to Whatnot: the app reads the show's parcels itself. */
  parcelsFromWhatnot?: boolean
  /** When Whatnot's orders for this show were last read, and whether that read began after it ended (nothing can be missing). Null: no Whatnot show is tied to it. */
  ordersRead?: { at: string | null; final: boolean; live: boolean } | null
}
export interface PickItem {
  skuId: number
  code: string
  product: string
  variant: string
  quantity: number
  orders: number
  /** How many of `quantity` are gifts given with a win. */
  gifts?: number
}
/** A win Whatnot says is paid whose product is still to pick: a row of the pick list to settle. */
export interface ToPick {
  saleId: number
  orderId: number | null
  buyer: string
  lot: string
  item: string
  quantity: number
  priceCents: number | null
  reviewId: number | null
  /** What the winner typed, as the pick worker read it once the show was over. */
  pick: { state: PickFound['state']; spot?: string; name?: string } | null
}
export interface ReconcileRow {
  buyer: string
  item: string
  quantity: number
  priceCents: number | null
  status: string
  externalId: string | null
  action: 'mark_paid' | 'cancel' | 'decline' | 'unchanged' | 'unmatched' | 'skip' | 'record' | 'recorded' | 'reopen'
  saleId: number | null
  note: string | null
}

// ---------- dashboard / reports (Phases 8–9) ----------
export interface ShowTiles {
  showId: number
  date: string
  startedAt: string
  updatedAt: string
  live: boolean
  messages: number
  itemsSold: number
  buyers: number
  red: number
  bundles: number
  ultra: number
  mega: number
  quickHit: number
  gifts: number
  /** Wins where nothing was picked (the sale names no item). */
  noPicks: number
  /** Auctions that ended without a winner. */
  noWinner: number
  cancelled: number
  revenuePaidCents: number
  revenuePendingCents: number
  /** Wins Whatnot says are paid whose product is still to pick, and their money: shown apart,
   * never part of revenuePaidCents. */
  toPick?: number
  revenueToPickCents?: number
  /** Everything sold so far (paid, awaiting, and to pick), added up by the server. */
  revenueSoldCents?: number
  orders: Record<string, number>
  toFulfil: number
  openReviews: number
}
export type WalkAwayOutcome = 'no_item' | 'cancelled' | 'payment_failed' | 'unpaid' | 'unconfirmed'
/** A winner with nothing to pack for the show (dashboard.winners_without_purchase). */
export interface WalkAway {
  buyer: string
  outcome: WalkAwayOutcome
  label: string
  item: string
  quantity: number
  seq: number | null
  saleId: number | null
  note: string
}
export interface TopBuyer {
  buyer: string
  items: number
  paidCents: number
  shows: number
}
export interface TopSku {
  skuId: number
  code: string
  product: string
  variant: string
  sold: number
  paidCents: number
  available: number
  short: number
  sellThrough: number | null
}
export interface LowStockItem {
  skuId: number
  code: string
  product: string
  available: number
  short: number
  lowAt: number
  sold: number
}
export interface Attention {
  openReviews: number
  reviewReasons: Record<string, number>
  toFulfil: number
  fulfilItems: number
  fulfilOldestShow: string | null
  lowStock: number
  oversold: LowStockItem[]
  unreconciledShows: { showId: number; date: string; pendingCents: number; openSales: number }[]
  live: (ShowTiles & { pace: number[] }) | null
  /** Whatnot says a show is live while no laptop is recording it (well). */
  liveGaps?: LiveGap[]
}
/** A live show with no laptop recording it, one that began late, or one whose chat stopped. `showId`: the app's show to open, when it has one. */
export interface LiveGap {
  showId: number | null
  title: string
  code: 'no_recording' | 'late_recording' | 'no_chat'
  minutes: number
}
/** What a person should know about reading Whatnot: reads that keep failing, or orders behind a show. */
export interface WhatnotNotice {
  code: 'reads_failing' | 'orders_behind'
  minutes: number
}
export interface NavCounts {
  openReviews: number
  toFulfil: number
  live: boolean
  /** The Whatnot connection needs a person (rejected token, missing permission). */
  whatnotProblem?: boolean
  /** Whatnot reads that keep failing, or orders behind a show (shown to every role). */
  whatnotNotice?: WhatnotNotice | null
}

// ---------- Whatnot Seller API connection ----------
/** Why calls to Whatnot are failing, as a code the page turns into words (labels.ts). */
export type WhatnotProblem = 'token_rejected' | 'no_permission' | 'wrong_account' | 'unreachable' | 'token_missing'
export interface WhatnotStatus {
  /** The server has an access token at all (the developer sets it; it is never shown). */
  configured: boolean
  connected: boolean
  username: string | null
  connectedAt: string | null
  lastCheckedAt: string | null
  problem: WhatnotProblem | null
  /** 'shadow': orders are compared and a person applies them; 'auto': applied as they arrive. */
  ordersMode: 'shadow' | 'auto'
  webhooks: { configured: boolean; url: string | null; lastEventAt: string | null; waiting?: number }
  sync: { resource: string; lastOkAt: string | null; failing: boolean }[]
  /** Recent recordings of shows another Whatnot account than the connected one went live on. */
  otherAccountRecordings?: number
  /** Every account of the shop: the main one first, then the others that are connected. */
  accounts?: WhatnotAccount[]
}
/** One of the shop's Whatnot accounts (Settings → Whatnot). */
export interface WhatnotAccount {
  id: number
  username: string
  main: boolean
  connected: boolean
  problem: WhatnotProblem | null
  ordersMode: 'shadow' | 'auto'
  lastCheckedAt: string | null
}
/** GET /api/whatnot/accounts/available: an account the server holds a token for, not connected. */
export interface WhatnotAccountOffer {
  key: string
  username: string
}
export interface Overview {
  shows: ShowTiles[]
  totals: Record<string, number>
  topBuyers: TopBuyer[]
  topSkus: TopSku[]
  lowStock: LowStockItem[]
  attention: Attention
}

/** A show as Whatnot has it. `id` is this app's id for it. */
/** How well the app read a show (api services/show_score.py). Every win is in one group. */
export interface ShowScore {
  over: boolean
  /** null while the show is on. Only of the wins recorded here while `missed` is null. */
  percent: number | null
  /** Nothing to put right by hand, checked against Whatnot's own orders. */
  clean: boolean
  wins: number
  auto: number
  confirmed: number
  byHand: number
  waiting: number
  leftUnnamed: number
  /** Paid orders on Whatnot with no sale here; null: not known. */
  missed: number | null
  wrongSuggestion: number
  /** Wins the recorded chat never showed; null: no chat was recorded. */
  notInChat: number | null
  stockOff: { products: number; units: number } | null
}

export interface WhatnotShowInfo {
  id: number
  title: string
  status: string
  startsAt: string | null
  endedAt: string | null
  url: string | null
  ordersReadAt: string | null
  /**
   * Only on the show's Payments tab: the app treats the show as over although Whatnot gave no
   * end time. `time`: 12 hours have passed since it began; `laptop`: the show laptop saw the
   * page move on to another channel. Null when Whatnot's own word stands.
   */
  assumedEnd?: { by: 'time' | 'laptop'; at: string | null } | null
}
/** Whatnot's orders for a show next to the app's sales (GET /api/shows/:id/whatnot). */
export interface WhatnotCompare {
  connected: boolean
  mode?: 'shadow' | 'auto'
  /** Who matched the recording to the Whatnot show: by time, a person, or made from Whatnot's record. */
  link?: 'auto' | 'manual' | 'made' | 'split' | null
  show?: WhatnotShowInfo | null
  choices?: WhatnotShowInfo[]
  /** The show ended and every order was read since: only then is a sale with no order called out. */
  complete?: boolean
  /** noBuyer / unreadable: items left out; noItems: orders Whatnot listed no items for; leftOut: orders
   * left out for an unreadable item or no items, the first few named in leftOutOrders ("#… from …");
   * blind: most orders name no buyer, so none can be matched. */
  info?: {
    orders: number
    giveaways: number
    noBuyer: number
    noBuyerPaid?: number
    unreadable?: number
    noItems?: number
    leftOut?: number
    leftOutOrders?: string[]
    blind?: boolean
  } | null
  summary?: Record<string, number>
  rows?: ReconcileRow[]
  uncovered?: { saleId: number; buyer: string; item: string; quantity: number; priceCents: number | null; status: string }[]
  queued?: boolean
  applied?: Record<string, number>
}

// ---------- Shipping: one label per Whatnot package (GET /api/shipping/shows/:id) ----------
/** Where a buyer's shipping stands; the page turns the code into words (labels.ts). */
export type ShippingState = 'none' | 'no_parcel' | 'wait' | 'shared' | 'reading' | 'ready' | 'second' | 'hold' | 'pickup' | 'labelled' | 'shipped' | 'failed' | 'other'
export interface ShippingPackage {
  id: number
  status: string
  /** Items of this show in the package, and items of another show bundled with them. */
  items: number
  otherItems: number
  /** Those other items belong to a show that is live now: the bundle is still filling. */
  liveElsewhere: boolean
  tracking: string | null
  carrier: string | null
  labelReady: boolean
  dueAt: string | null
  /** What Whatnot wants done before it ships (codes; labels.ts has the words). */
  holds: string[]
  pickup: boolean
  /** The package in Seller Hub. */
  url: string | null
  labelRequestedAt: string | null
  labelProblem: string | null
  /** "Make labels" would ask for this package's label right now (the server decides). */
  askable: boolean
  /** When its label was last opened to print from here; "Print labels" skips it then. */
  printedAt?: string | null
  /** Items of cancelled orders still listed in this labelled package: its label may list them. */
  cancelledItems?: number
}
export interface ShippingBuyer {
  buyer: string | null
  items: number
  /** Items in no package on Whatnot that ships: none at all, or only one Whatnot cancelled (those are listed under that package). */
  unplaced: number
  packages: ShippingPackage[]
  state: ShippingState
  orderId: number | null
  orderStatus: OrderStatus | null
}
export interface Shipping {
  showId: number
  showDate?: string
  connected: boolean
  matched: boolean
  mode?: 'shadow' | 'auto'
  /** complete: the show ended and all its orders and packages were read after that. */
  show?: { title: string; status: string; ended: boolean; complete: boolean }
  buyers: ShippingBuyer[]
  totals: Partial<Record<ShippingState | 'buyers', number>>
  /** How many labels "Make labels" would ask Whatnot for right now. */
  labelsToMake?: number
  /** Labels that exist and have not been printed from here; and the ones that have. */
  labelsToPrint?: number
  labelsPrinted?: number
  /** Orders the carrier already has that the app still shows as waiting. */
  toMarkShipped?: number
  queued?: boolean
  requested?: number
  marked?: number
}

// ---------- Whatnot's own numbers: a show's results and the financial ledger ----------
/** Whatnot's ledger for a show or a span of days, as Whatnot states it (cents, signed). */
export interface WhatnotFigures {
  /** The shop's currency: the only one summed. Lines in any other are counted, not added. */
  currency?: string
  otherCurrencyLines?: number
  /** The sum of Whatnot's own ledger lines. */
  netCents: number
  kinds: { kind: string; lines: number; cents: number }[]
  /** The fees Whatnot lists on order earnings (codes; labels.ts has the words). */
  fees: Record<string, number>
  itemPricesCents: number
  costOfGoodsCents: number | null
  through: string | null
}
/** GET /api/dashboard/shows/:id → `whatnot` (null for those who may not read reports). */
export interface WhatnotRecap {
  title: string
  /** The access token may not read reports, so Whatnot will not give the show's results. */
  resultsNotAllowed?: boolean
  /** GENERATED | PENDING | NOT_ENDED | WILL_NOT_BE_CALCULATED | null (never asked) */
  resultsStatus: string | null
  resultsAt: string | null
  results: Record<string, number> | null
  ledger: WhatnotFigures | null
}
/** GET /api/whatnot/ledger */
export interface WhatnotLedger {
  connected: boolean
  lines?: number
  building?: boolean
  lastImportedAt?: string | null
  /** The access token may not read reports. */
  notAllowed?: boolean
  lastFailed?: boolean
  unreadable?: boolean
  /** Lines of the latest report that are not in the figures: unreadable, or repeating a transaction id. */
  skippedLines?: number
  repeatedLines?: number
  days?: number
  recent?: WhatnotFigures | null
  shows?: { showId: number | null; title: string; startedAt: string | null; netCents: number; lines: number }[]
}

/** GET /api/dashboard/whatnot?days= : the dashboard's money as Whatnot states it. */
export interface WhatnotSales {
  /** Item prices of the period's paid orders (no shipping, no tax); giveaways never added in. */
  paidCents: number
  orders: number
  items: number
  buyers: number
  averageOrderCents: number
  /** Orders whose payment Whatnot is still taking. */
  pendingCents: number
  pendingOrders: number
  cancelledCents: number
  cancelledOrders: number
  /** What Whatnot took off the paid orders (sales are after it). */
  discountCents: number
  /** What Whatnot took off the cancelled orders (their price above is after it). */
  cancelledDiscountCents: number
  /** Sales before discounts and cancellations: Whatnot's own "Gross Sales" reading. */
  grossCents: number
  giveaways: number
  /** Orders in a currency other than the shop's: counted, never added in. */
  otherCurrencyOrders: number
  /** The shipping buyers paid on the same paid orders: beside the sales, never in them. */
  shippingCents?: number
  /** Sales plus that shipping: what Whatnot's own screens read (no tax in it). */
  withShippingCents?: number
}
export interface WhatnotTopBuyer {
  /** The name the buyer uses now (one row per Whatnot account). */
  buyer: string
  paidCents: number
  orders: number
  shows: number
  /** Bought here before the period (a returning customer); false: a new one. */
  returning: boolean
}
/** Whatnot's figures for one of the dashboard's shows (this app's id), all its orders; or,
 * for a second recording of the same Whatnot show, which recording carries them. */
export type WhatnotShowMoney = WhatnotShowFigures | { showId: number; sameAsShowId: number }
export interface WhatnotShowFigures {
  showId: number
  paidCents: number
  pendingCents: number
  orders: number
  items: number
  buyers: number
  /** The sum of Whatnot's ledger lines for the show; null before any is read. */
  netCents: number | null
}
export interface WhatnotCustomerSide {
  buyers: number
  orders: number
  paidCents: number
}
export interface WhatnotCustomers {
  new: WhatnotCustomerSide
  returning: WhatnotCustomerSide
  /** How far back "returning" can see: where every order is read once the older orders are
   * (`ordersCompleteSince`), else the oldest Whatnot order the app holds. */
  knownSince: string | null
}
export interface WhatnotMoneyData {
  connected: true
  days: number
  currency: string
  ordersReadAt: string | null
  /** The days the app has proved it holds every order Whatnot has for the shop: from this
   * one to `ordersCompleteUntil` (a daily top-up moves that one forward). Null while the
   * older orders are still being read (the earlier days may then be short). */
  ordersCompleteSince: string | null
  ordersCompleteUntil?: string | null
  sales: WhatnotSales
  /** Paid sales split by customer: returning = a paid order with the shop before the period. */
  customers: WhatnotCustomers
  /** The period's ledger (null before any line is read). */
  ledger: WhatnotFigures | null
  /** Commission and payment processing (with their taxes), as the ledger lists them. */
  feesCents: number | null
  ledgerStatus: Pick<WhatnotLedger, 'lines' | 'building' | 'lastImportedAt' | 'notAllowed' | 'lastFailed'>
  topBuyers: WhatnotTopBuyer[]
  shows: WhatnotShowMoney[]
}
export type WhatnotMoney = { connected: false } | WhatnotMoneyData

/** GET /api/shows/:id/laptop-data (owner): what deleting the laptop's data removes and keeps. */
export interface LaptopDataPreview {
  /** Nothing at all on the show (no chat, sale, order or question): deleting only takes it off the list. */
  empty?: boolean
  messages: number
  sales: number
  /** Sales still standing: each is closed, its stock put back unless already packed. */
  standing: number
  /** Already picked, packed or shipped: not counted back (a person's call). */
  inPackage: number
  /** Wins another laptop's recording of the same stream also has: their sales move there. */
  moved: number
  orders: number
  reviews: number
  /** Sales Whatnot's orders made or vouched for: kept. */
  keptFromWhatnot: number
  /** Why it cannot be done now, in words; empty when it can. */
  blockers: string[]
}
/** DELETE /api/shows/:id/laptop-data */
export interface LaptopDataDeleted {
  /** The show, when what came from Whatnot keeps it; null when it is gone. */
  showId: number | null
  date: string
  messages: number
  sales: number
  cancelled: number
  inPackage: number
  moved: number
  orders: number
  reviews: number
  kept: boolean
}

/** GET /api/shows/:id → split: the shows here that are one show on Whatnot (more than one). */
export interface ShowSplit {
  /** The show that stays when they are merged (the laptop's recording). */
  keeper: number
  shows: number[]
}
/** GET /api/shows/:id/merge (owner): what merging the shows of one Whatnot show would move. */
export interface ShowMergePreview {
  keeper: number | null
  /** Shows with no laptop chat that fold into the keeper and are then gone. */
  folded: number[]
  /** Other laptop recordings of the show: they stay as they are. */
  laptops: number[]
  sales: number
  orders: number
  /** Buyers whose two orders become one. */
  joined: number
  reviews: number
  /** Whatnot's parcel lines read for the show. */
  lots: number
  /** Why it cannot be done now, in words; empty when it can. */
  blockers: string[]
}
/** POST /api/shows/:id/merge */
export interface ShowMerged {
  showId: number
  shows: number
  sales: number
  orders: number
  joined: number
}

/** What the team says about a buyer: someone to look after, or someone to keep an eye on. */
export type BuyerFlag = 'vip' | 'watch'
/** What a buyer bought, from the shop's sales. A "show" is a show date. */
export interface BuyerFigures {
  /** Items that still stand (not cancelled, payment not failed). */
  items: number
  /** What was paid for. */
  paidCents: number
  shows: number
  firstShow: string | null
  lastShow: string | null
  cancelled: number
  failed: number
}
export interface BuyerRow extends BuyerFigures {
  username: string
  /** Names they have also bought under. */
  names: string[]
  flag: BuyerFlag | null
  hasNote: boolean
}
export interface BuyerList {
  buyers: BuyerRow[]
  total: number
  counts: { all: number; vip: number; watch: number; noted: number }
  limit: number
  offset: number
}
export interface BuyerProblem {
  saleId: number
  showId: number
  showDate: string
  item: string
  quantity: number
  priceCents: number | null
  status: SaleStatus
}
export interface BuyerProfile extends BuyerFigures {
  username: string
  names: string[]
  /** False for a name nobody has won under or said anything about. */
  known: boolean
  /** Whatnot named the account: a new username lands on this page by itself. */
  followed: boolean
  flag: BuyerFlag | null
  note: string | null
  notedBy: string | null
  notedAt: string | null
  gifts: number
  problems: BuyerProblem[]
}
/** lower-case name → the team's flag and whether there is a note, for every flagged or noted buyer. */
export type BuyerFlags = Record<string, { flag: BuyerFlag | null; note: boolean }>

/** One listing in the shop's Whatnot catalog, next to the product here it is linked to. */
export interface WhatnotListing {
  id: number
  title: string
  /** "Red / L" */
  options: string
  skuCode: string | null
  priceCents: number | null
  /** Whatnot's own count, as last read. */
  onWhatnot: number | null
  url: string | null
  /** Who decided: a matching code, a person, or a person's "none of ours" ('off'). */
  link: 'code' | 'person' | 'off' | null
  /** `canSell` is what the shop can still sell of the product: never below zero. */
  sku: { id: number; code: string; name: string; canSell: number } | null
  /** How many listings the linked product has on Whatnot, and what they offer together (null when Whatnot gave no count). */
  listings: number
  offered: number | null
  /** Everything Whatnot offers for the product is not what the shop can sell. */
  differs: boolean
}
export interface WhatnotCatalog {
  connected: boolean
  readAt: string | null
  /** The access token may not read the catalog. */
  notAllowed: boolean
  listings: WhatnotListing[]
  counts: { all: number; linked: number; undecided: number; differs: number }
}

/** A giveaway Whatnot lists for a show, and the product a person said it was (null: waiting). */
/** The Orders page's three tabs: every buyer of a show is in one (`services/order_board.py`). */
export type BoardTab = 'review' | 'pack' | 'shipped'
/** A buyer's badge: what they have paid and on how many show dates, both (`buyers.tier_of`). */
export type BuyerTier = 'gold' | 'silver' | 'copper'
export interface BoardCounts {
  review: number
  pack: number
  shipped: number
  /** Of `review`: orders Whatnot cancelled with nothing else to do (the page can leave them out). */
  cancelled: number
}
/** One show on the Orders page, with how many buyers wait in each tab. */
export interface BoardShow extends BoardCounts {
  showId: number
  showDate: string
  /** The show's title on Whatnot, once matched. */
  title: string | null
}
/** One buyer of one show: every win (the order) and every Whatnot giveaway, in one tab. */
export interface BoardBuyer {
  username: string
  tab: BoardTab
  orderId: number | null
  /** Null for a buyer who won only giveaways: handled like an order, marked as a giveaway. */
  order: Order | null
  giveaways: Giveaway[]
  giveawayOnly: boolean
  cancelled: boolean
  /** A cancelled order with nothing else of theirs to do: "Hide cancelled orders" leaves it out. */
  hideable: boolean
  /** Giveaway-only buyers: where Whatnot says the parcel is. */
  parcel: ParcelState | null
  /** A manager marked the box ready to pack although something still waited. */
  readyMarked: boolean
  mayMarkReady: boolean
  tier: BuyerTier | null
  /** Show dates the buyer has bought on, this one included. */
  shows: number
}
export interface ShowBoard {
  showId: number
  showDate: string
  title: string | null
  counts: BoardCounts
  buyers: BoardBuyer[]
}
export interface Giveaway {
  id: number
  buyer: string
  title: string
  quantity: number
  showId: number
  showDate: string
  wonAt: string | null
  /** Whatnot cancelled it: nothing ships, and a product still on it should be taken off. */
  cancelled: boolean
  product: { id: number; code: string; name: string; productName: string } | null
}
