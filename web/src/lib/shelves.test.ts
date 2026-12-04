import { describe, expect, test } from 'vitest'
import { EMPTY, LETTERS, arrivals, codesOf, nextLetter, payload, productFixed, savedProducts, type DraftUnit, type ShelfLayout } from './shelves'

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

describe('what a win fixes', () => {
  const layout: ShelfLayout = {
    version: 3,
    units: [
      {
        letter: 'A',
        shelves: [
          [
            { spot: 'A1', number: 1, skuId: 5, code: 'RED', name: 'Red', inUse: true, quantity: 2 },
            { spot: 'A2', number: 2, skuId: null, code: null, name: null, inUse: false, quantity: null },
            { spot: 'A3', number: 3, skuId: 6, code: 'BLU', name: 'Blue', inUse: true, quantity: null },
          ],
        ],
      },
    ],
  }
  const saved = savedProducts(layout)

  test('a typed spot with a product keeps it; an untyped one and an empty one may change', () => {
    expect(productFixed('A1', saved, true, ['A1', 'A2'])).toBe(true)
    expect(productFixed('A2', saved, true, ['A1', 'A2'])).toBe(false)
    expect(productFixed('A3', saved, true, ['A1', 'A2'])).toBe(false)
  })

  test('when who typed what cannot be told, every spot with a product keeps it', () => {
    expect(productFixed('A1', saved, true, null)).toBe(true)
    expect(productFixed('A3', saved, true, null)).toBe(true)
    expect(productFixed('A2', saved, true, null)).toBe(false)
  })

  test('nothing is fixed before the first win, nor a spot added since', () => {
    expect(productFixed('A1', saved, false, null)).toBe(false)
    expect(productFixed('A4', saved, true, null)).toBe(false)
  })
})
