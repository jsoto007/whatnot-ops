/**
 * Shelving units, as the editor holds them (api/app/services/shelf_layouts.py is the source of
 * truth). A unit is a letter and a stack of shelves; its spots number on from the top shelf down,
 * left to right, so a spot's code ("A7") comes from where it sits and is never typed.
 */
import { apiGet } from './api'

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
 * The shop's shelves, which every show uses until a person changes them, and what the shows on
 * now that have wins hold fixed: `liveWithWins` names them, `typedSpots` are the spots their
 * winners typed after a win (null = every spot with a product, because a laptop's clock cannot
 * tell who typed what).
 */
export interface ShopShelves {
  layout: ShelfLayout
  hasWins: boolean
  liveWithWins: string[]
  typedSpots: string[] | null
}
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

/** Every saved code with its product, to tell what a win has fixed. */
export function savedProducts(layout: ShelfLayout): Map<string, number | null> {
  const out = new Map<string, number | null>()
  for (const u of layout.units) for (const row of u.shelves) for (const s of row) out.set(s.spot, s.skuId)
  return out
}

/**
 * Whether a spot's product is fixed: on a show with wins, a saved spot that held a product and a
 * winner typed after their win keeps it (or every such spot, when who typed what cannot be told).
 * Its count can still change.
 */
export function productFixed(code: string, saved: Map<string, number | null>, wins: boolean, typed: string[] | null): boolean {
  if (!wins || saved.get(code) == null) return false
  return typed === null || typed.includes(code)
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
