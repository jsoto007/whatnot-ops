import { describe, expect, test } from 'vitest'
import { ApiError } from './api'
import { EMPTY, LETTERS, arrivals, codesOf, leftOf, leftOnUnit, nextLetter, payload, picksASpot, picksAsked, type DraftUnit, type LayoutSpot } from './shelves'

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

describe('the question a save that changes picks answers with', () => {
  const move = { key: '7:A1:1>2', show: 'Tue, Dec 9 · Tech Drop', code: 'A1', was: 'Red', now: 'Blue', gone: false }
  test('is read off the 409 the server sent', () => {
    expect(picksAsked(new ApiError(409, 'This changes what winners picked.', { error: 'x', picksMoved: [move], unknownTyped: true }))).toEqual({ picksMoved: [move], unknownTyped: true })
  })
  test('is never a stale save or any other error', () => {
    expect(picksAsked(new ApiError(409, 'Someone else changed these shelves', { error: 'x' }))).toBeNull()
    expect(picksAsked(new ApiError(409, 'x', { picksMoved: [] }))).toBeNull()
    expect(picksAsked(new ApiError(400, 'x', { picksMoved: [move] }))).toBeNull()
    expect(picksAsked(new Error('offline'))).toBeNull()
  })
})

describe('how a spot reads on the live board', () => {
  const at = (quantity: number | null, skuId: number | null = 4): LayoutSpot => ({ spot: 'A1', number: 1, skuId, code: 'HOLO', name: 'Holo slab', inUse: true, quantity })
  const read = (s: LayoutSpot, picked: number, unread = false) => {
    const l = leftOf(s, picked, unread)
    return [l.kind, l.big, l.unit, l.tag]
  }
  test('its count less the wins that took it: plenty, low at two or fewer, gone, over', () => {
    expect(read(at(6), 2)).toEqual(['plenty', '4', 'left', ''])
    expect(read(at(6), 4)).toEqual(['low', '2', 'left', 'LOW'])
    expect(read(at(3), 3)).toEqual(['gone', '0', 'left', 'GONE'])
    expect(read(at(5), 6)).toEqual(['over', '1', 'over', 'OVER'])
    expect(leftOf(at(5), 6, false).aria).toBe('A1: Holo slab, 1 more picked than were there')
  })
  test('a spot with no count says how many were picked; an empty one says nothing', () => {
    expect(read(at(null), 2)).toEqual(['uncounted', '—', '2 picked · not counted', ''])
    expect(read(at(null, null), 0)).toEqual(['empty', '', '', ''])
  })
  test('when a clock hides who typed what, the count put there stands, not counted down', () => {
    expect(read(at(6), 4, true)).toEqual(['uncounted', '6', 'put there · not counted down', ''])
  })
  test("a unit's total never takes a spot below none", () => {
    const unit = { letter: 'A', shelves: [[at(6), { ...at(5), spot: 'A2' }], [{ ...at(null), spot: 'A3' }]] }
    expect(leftOnUnit(unit, { A1: 2, A2: 9, A3: 4 })).toBe(4)
  })
})

describe('picksASpot', () => {
  test.each([
    ['I pick A24', true],
    ['b4 please', true],
    ['A24 a24', true],
    ['B4 or C9', false],
    ['nice hit!', false],
    ['#520 sold', false],
    ['B2B shipping?', false],
    ['size A1234', false],
  ])('%s → %s', (text, want) => expect(picksASpot(text)).toBe(want))
})
