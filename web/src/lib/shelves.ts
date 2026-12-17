/**
 * Shelving units, as the editor holds them (api/app/services/shelf_layouts.py is the source of
 * truth). A unit is a letter and a stack of shelves; its spots number on from the top shelf down,
 * left to right, so a spot's code ("A7") comes from where it sits and is never typed.
 */
import { ApiError, apiGet } from './api'

/** One spot as the API sends it. */
export interface LayoutSpot {
  spot: string
  number: number
  skuId: number | null
  code: string | null
  name: string | null
  inUse: boolean
  quantity: number | null
}
export interface LayoutUnit {
  letter: string
  shelves: LayoutSpot[][]
}
export interface ShelfLayout {
  version: number
  units: LayoutUnit[]
}
/**
 * The shop's shelves, which every show uses until a person changes them, and the shows on now
 * that have wins (`liveWithWins`, by name). Which winners' picks a save changes is the save's own
 * answer (`picksAsked`).
 */
export interface ShopShelves {
  layout: ShelfLayout
  hasWins: boolean
  liveWithWins: string[]
  /** The winner's-pick shows on now, by name: the live board is offered while there is one. */
  onNow: string[]
}

/**
 * One show on now, for the live board (GET /api/shelves/board): the shelves it uses and how many
 * standing wins took each spot so far, read from what each winner last typed after their win.
 * `unread`: a laptop's clock hides who typed what, so nothing is counted down.
 */
export interface LiveBoard {
  showId: number
  show: string
  layout: ShelfLayout
  picked: Record<string, number>
  unread: boolean
}

/** At or under this many left, a spot reads LOW (the approved board: "Low: 2 or fewer"). */
export const LOW_AT = 2

export type LeftKind = 'empty' | 'uncounted' | 'plenty' | 'low' | 'gone' | 'over'
export interface SpotLeft {
  kind: LeftKind
  /** The big number: how many left, how many over, or the count put there. */
  big: string
  /** The words beside it. */
  unit: string
  tag: '' | 'LOW' | 'GONE' | 'OVER'
  aria: string
}

/**
 * How a spot reads on the live board: its count less the wins that took it. A spot with no count
 * says how many were picked and that it is not counted; when a clock hides who typed what, every
 * spot shows the count put there, not counted down.
 */
export function leftOf(s: LayoutSpot, picked: number, unread: boolean): SpotLeft {
  if (s.skuId === null) return { kind: 'empty', big: '', unit: '', tag: '', aria: `${s.spot}: empty` }
  const name = s.name ?? 'A product'
  if (unread) {
    const put = s.quantity === null ? '—' : String(s.quantity)
    return { kind: 'uncounted', big: put, unit: s.quantity === null ? 'not counted' : 'put there · not counted down', tag: '', aria: `${s.spot}: ${name}, not counted down` }
  }
  if (s.quantity === null) return { kind: 'uncounted', big: '—', unit: `${picked} picked · not counted`, tag: '', aria: `${s.spot}: ${name}, not counted, ${picked} picked` }
  const left = s.quantity - picked
  if (left < 0) return { kind: 'over', big: String(-left), unit: 'over', tag: 'OVER', aria: `${s.spot}: ${name}, ${-left} more picked than were there` }
  if (left === 0) return { kind: 'gone', big: '0', unit: 'left', tag: 'GONE', aria: `${s.spot}: ${name}, none left` }
  if (left <= LOW_AT) return { kind: 'low', big: String(left), unit: 'left', tag: 'LOW', aria: `${s.spot}: ${name}, ${left} left` }
  return { kind: 'plenty', big: String(left), unit: 'left', tag: '', aria: `${s.spot}: ${name}, ${left} left` }
}

/** How many are left on a unit: each counted spot's own, never below none. */
export function leftOnUnit(unit: LayoutUnit, picked: Record<string, number>): number {
  return unit.shelves.flat().reduce((n, s) => (s.skuId === null || s.quantity === null ? n : n + Math.max(0, s.quantity - (picked[s.spot] ?? 0))), 0)
}

export const BOARD_KEY = ['shelves', 'board']
/** Read again this often while the board is open: winners type their spots all show long. */
export const BOARD_EVERY_MS = 5_000
export const fetchBoards = async () => (await apiGet<{ boards: LiveBoard[] }>('/api/shelves/board')).boards
/** Where units can be copied from (GET /api/shelves/sources). */
export interface CopySource {
  kind: 'shop' | 'show'
  showId?: number
  date?: string
  title?: string
  units: number
  letters: string[]
}

/** A spot being edited: a product or none, a count or none. */
export interface Cell {
  skuId: number | null
  quantity: number | null
  code: string | null
  name: string | null
  inUse: boolean
}
export interface DraftUnit {
  letter: string
  shelves: Cell[][]
}

export const LETTERS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
export const MAX_UNITS = LETTERS.length
export const MAX_UNIT_SPOTS = 99
export const MAX_SHELVES = 20
export const MAX_QUANTITY = 9999

export const EMPTY: Cell = { skuId: null, quantity: null, code: null, name: null, inUse: false }

export function draftOf(layout: ShelfLayout): DraftUnit[] {
  return layout.units.map((u) => ({
    letter: u.letter,
    shelves: u.shelves.map((row) => row.map((s) => ({ skuId: s.skuId, quantity: s.quantity, code: s.code, name: s.name, inUse: s.inUse }))),
  }))
}

/** The body of a save: an empty spot is null (it carries no count). */
export function payload(units: DraftUnit[]) {
  return units.map((u) => ({
    letter: u.letter,
    shelves: u.shelves.map((row) => row.map((c) => (c.skuId === null ? null : { skuId: c.skuId, quantity: c.quantity }))),
  }))
}

/** Each spot's code, shelf by shelf: numbers run on from the top shelf down. */
export function codesOf(unit: DraftUnit): string[][] {
  let n = 0
  return unit.shelves.map((row) => row.map(() => `${unit.letter}${++n}`))
}

export function spotCount(unit: DraftUnit): number {
  return unit.shelves.reduce((n, row) => n + row.length, 0)
}

/** The first letter no unit has, or null when all 26 are used. */
export function nextLetter(units: { letter: string }[]): string | null {
  const taken = new Set(units.map((u) => u.letter))
  return [...LETTERS].find((x) => !taken.has(x)) ?? null
}

/**
 * How copied units arrive in the target, as the server decides it (shelf_layouts.copy): a unit
 * keeps its letter when the target has none of it, so its codes still name the same spots;
 * otherwise it takes the next free letter, never one another copied unit keeps. Null when there
 * is no room for them all.
 */
export function arrivals(chosen: string[], target: string[]): { from: string; to: string }[] | null {
  const taken = new Set(target)
  const free = [...LETTERS].filter((x) => !taken.has(x))
  if (chosen.length > free.length) return null
  const own = new Set(chosen.filter((x) => !taken.has(x)))
  const spare = free.filter((x) => !own.has(x))
  let i = 0
  return chosen.map((from) => ({ from, to: own.has(from) ? from : spare[i++] }))
}

/**
 * A winner's pick a save would change, as the server worked it out at the save
 * (api/app/services/shelf_layouts.py `PicksMoved`): the show, the spot they typed, and the product
 * it named and will name. `key` is what "Save anyway" sends back to say the person saw it.
 */
export interface PickMove {
  key: string
  show: string
  code: string
  was: string | null
  now: string | null
  /** The spot itself goes away. */
  gone: boolean
}
/** The server's question: a save or copy that changes winners' picks wrote nothing (409). */
export interface PicksAsked {
  picksMoved: PickMove[]
  /** A laptop's clock hid who typed what: every spot whose product changes is listed. */
  unknownTyped: boolean
}

/** The question a refused save carries, or null for any other error (a stale save among them). */
export function picksAsked(e: unknown): PicksAsked | null {
  if (!(e instanceof ApiError) || e.status !== 409) return null
  const body = e.body as Partial<PicksAsked> | undefined
  return body && Array.isArray(body.picksMoved) && body.picksMoved.length ? { picksMoved: body.picksMoved, unknownTyped: body.unknownTyped === true } : null
}

/** "Tue, Dec 9 · Tech Drop is on now", naming each show the picks are in. */
export function onNowWords(asked: PicksAsked): string {
  const shows = [...new Set(asked.picksMoved.map((m) => m.show))]
  return `${shows.join(' and ')} ${shows.length > 1 ? 'are' : 'is'} on now`
}

export const SHELVES_KEY = ['shelves', 'shop']

export const fetchShopShelves = () => apiGet<ShopShelves>('/api/shelves')

/** What one show used, to copy from (read only: nobody lays out a show apart from the shop). */
export async function fetchShowLayout(showId: number): Promise<ShelfLayout> {
  return (await apiGet<{ layout: ShelfLayout }>(`/api/shows/${showId}/shelves`)).layout
}

/** A spot's stock, in words: "38 in stock", "None in stock", "4 short". */
export function stockWords(available: number): string {
  if (available > 0) return `${available} in stock`
  return available === 0 ? 'None in stock' : `${-available} short`
}

// The shelf spot codes a chat line names ("I pick A24", "b4 please"): a letter and 1 to 3 digits,
// standing alone. The same shape the server reads (`shelves._IN_CHAT`).
const SPOT_IN_CHAT = /(?<![A-Za-z0-9])[A-Za-z][0-9]{1,3}(?![A-Za-z0-9])/g

/** A chat line that picks a product: it names exactly one shelf spot. Only for showing it in light
 *  green on every chat view; it names, holds or moves nothing (chat is typed by anyone watching). */
export function picksASpot(text: string): boolean {
  const found = new Set((text.match(SPOT_IN_CHAT) ?? []).map((c) => c.toUpperCase()))
  return found.size === 1
}
