import { describe, expect, test } from 'vitest'
import { EMPTY, LETTERS, arrivals, codesOf, draftOf, nextLetter, payload, picksMoved, type DraftUnit, type ShelfLayout } from './shelves'

const cell = (skuId: number | null, quantity: number | null = null) => ({ ...EMPTY, skuId, quantity })

describe('numbering', () => {
  test('spots run on from the top shelf down, left to right, whatever each shelf holds', () => {
    const unit: DraftUnit = { letter: 'B', shelves: [[EMPTY, EMPTY, EMPTY], [EMPTY], [EMPTY, EMPTY]] }
    expect(codesOf(unit)).toEqual([['B1', 'B2', 'B3'], ['B4'], ['B5', 'B6']])
  })

  test('a new unit takes the first free letter', () => {
    expect(nextLetter([{ letter: 'A' }, { letter: 'C' }])).toBe('B')
    expect(nextLetter([...LETTERS].map((letter) => ({ letter })))).toBeNull()
  })

  test('a save sends an empty spot as null, never its count', () => {
    const units: DraftUnit[] = [{ letter: 'A', shelves: [[cell(4, 2), cell(null, 3)]] }]
    expect(payload(units)).toEqual([{ letter: 'A', shelves: [[{ skuId: 4, quantity: 2 }, null]] }])
  })
})

// The same cases as the API's copy tests (api/tests/test_shelf_layouts.py): the dialog's preview
// must say what the server will do.
describe('how copied units arrive', () => {
  test('a unit keeps its letter when the target has none of it', () => {
    expect(arrivals(['A', 'C'], ['A', 'B'])).toEqual([
      { from: 'A', to: 'D' },
      { from: 'C', to: 'C' },
    ])
  })

  test('units that are taken come under the next free letters, in order', () => {
    expect(arrivals(['A', 'B'], ['A', 'B'])).toEqual([
      { from: 'A', to: 'C' },
      { from: 'B', to: 'D' },
    ])
  })

  test('a free letter another copied unit keeps is skipped', () => {
    // A is taken, so it would take C, but C comes along and keeps its own letter.
    expect(arrivals(['A', 'C'], ['A'])).toEqual([
      { from: 'A', to: 'B' },
      { from: 'C', to: 'C' },
    ])
    expect(arrivals(['A', 'B'], ['A'])).toEqual([
      { from: 'A', to: 'C' },
      { from: 'B', to: 'B' },
    ])
  })

  test('no room for them all is said, never half a copy', () => {
    const full = [...LETTERS].slice(0, 25)
    expect(arrivals(['A'], full)).toEqual([{ from: 'A', to: 'Z' }])
    expect(arrivals(['A', 'B'], full)).toBeNull()
  })
})

describe('the picks a save re-points', () => {
  // A1 Red, A2 empty, A3 Blue on the top shelf; A4 Red on the one below.
  const spot = (n: number, sku: [number, string, string] | null) => ({ spot: `A${n}`, number: n, skuId: sku?.[0] ?? null, code: sku?.[1] ?? null, name: sku?.[2] ?? null, inUse: true, quantity: null })
  const RED: [number, string, string] = [5, 'RED', 'Red']
  const BLUE: [number, string, string] = [6, 'BLU', 'Blue']
  const layout: ShelfLayout = { version: 3, units: [{ letter: 'A', shelves: [[spot(1, RED), spot(2, null), spot(3, BLUE)], [spot(4, RED)]] }] }
  const cell = (sku: [number, string, string] | null) => (sku ? { skuId: sku[0], quantity: null, code: sku[1], name: sku[2], inUse: true } : { ...EMPTY })
  const draft = (...shelves: ([number, string, string] | null)[][]) => [{ letter: 'A', shelves: shelves.map((row) => row.map(cell)) }]

  test('nothing when the typed spots hold what they held, whatever else changes', () => {
    expect(picksMoved(layout, draftOf(layout), ['A1', 'A3'])).toEqual([])
    expect(picksMoved(layout, draft([RED, BLUE, BLUE], [RED]), ['A1', 'A3'])).toEqual([])
  })

  test('a typed spot whose product changes, goes or comes is named, in shelf order', () => {
    expect(picksMoved(layout, draft([BLUE, null, null], [RED]), ['A3', 'A1', 'A2'])).toEqual([
      { code: 'A1', was: 'Red', now: 'Blue', gone: false },
      { code: 'A3', was: 'Blue', now: null, gone: false },
    ])
    // An empty spot a winner typed gets a product: their pick now reads it.
    expect(picksMoved(layout, draft([RED, BLUE, BLUE], [RED]), ['A2'])).toEqual([{ code: 'A2', was: null, now: 'Blue', gone: false }])
  })

  test('numbers shifting re-point picks: a code is its place', () => {
    // A spot taken off the top shelf: A3 is now what was A4, and A4 is no more.
    expect(picksMoved(layout, draft([RED, null], [RED]), ['A3', 'A4'])).toEqual([
      { code: 'A3', was: 'Blue', now: 'Red', gone: false },
      { code: 'A4', was: 'Red', now: null, gone: true },
    ])
  })

  test('when who typed what cannot be told, every spot that held a product counts', () => {
    expect(picksMoved(layout, draft([BLUE, RED, BLUE], [null]), null)).toEqual([
      { code: 'A1', was: 'Red', now: 'Blue', gone: false },
      { code: 'A4', was: 'Red', now: null, gone: false },
    ])
  })

  test('A10 comes after A2, and a unit that goes takes its typed spots with it', () => {
    const many: ShelfLayout = { version: 1, units: [{ letter: 'A', shelves: [Array.from({ length: 10 }, (_, i) => spot(i + 1, RED))] }] }
    const moved = picksMoved(many, [] as DraftUnit[], ['A10', 'A2'])
    expect(moved.map((m) => [m.code, m.gone])).toEqual([
      ['A2', true],
      ['A10', true],
    ])
  })
})
