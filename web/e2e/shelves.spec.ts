import { expect, test, type Page } from '@playwright/test'
import { connectLaptop } from './laptop'

// The shop's shelves while a show is on air: shelves always save (Javier's call, 2026-12-04),
// a save that changes a spot a winner typed is answered with that pick first (the server writes
// nothing until the person saves anyway), and the live board counts each spot down. Names are
// made up.

const PW = 'correct-horse-battery'
const run = Date.now().toString(36)
const SHOW = new Date().toISOString()

async function signup(page: Page) {
  await page.goto('/signup')
  await page.getByLabel('Shop name').fill(`Shelves ${run}`)
  await page.getByLabel('Your name').fill('Olive Owner')
  await page.getByLabel('Email').fill(`shelves-${run}@shop.test`)
  await page.getByLabel('Password (10+ characters)').fill(PW)
  await page.getByLabel('I have read and accept the Sales Ops License and Data Terms').check()
  await page.getByRole('button', { name: 'Create shop' }).click()
  await expect(page).toHaveURL(/\/app$/)
}

async function addProduct(page: Page, name: string, code: string) {
  await page.getByRole('link', { name: 'Products' }).click()
  await page.getByLabel('Product name').fill(name)
  await page.getByLabel('SKU code (optional)').fill(code)
  await page.getByRole('button', { name: 'Add product' }).click()
  await expect(page.getByText(name).first()).toBeVisible()
}

async function putOn(page: Page, spot: RegExp, search: string, code: string) {
  await page.getByRole('button', { name: spot }).click()
  const panel = page.getByTestId('spot-panel')
  await panel.getByRole('searchbox', { name: 'Product on this spot' }).fill(search)
  await panel.getByRole('option', { name: new RegExp(code) }).click()
}

function row(seq: number, username: string, body: string) {
  return {
    id: (seq + 0x5000).toString(16).padStart(16, '0'),
    showId: SHOW,
    username,
    body,
    rawText: `${username} ${body}`.trim(),
    capturedAt: new Date(Date.parse(SHOW) + seq * 1000).toISOString(),
    seq,
  }
}

test('a show on air takes every save; a save that changes a pick a winner typed says so first', async ({ page, request }) => {
  await signup(page)
  await addProduct(page, 'Glow serum', 'GLOW')
  await addProduct(page, 'Teal kit', 'TEAL')

  // The shop lays out its shelves before the show.
  await page.getByRole('link', { name: 'Shelves' }).click()
  await page.getByRole('button', { name: '+ Add unit' }).click()
  await putOn(page, /^A1:/, 'glow', 'GLOW')
  await page.getByRole('button', { name: 'Save shelves' }).click()
  await expect(page.getByTestId('shelf-version')).toHaveText('SAVED · V1')

  // The shelves themselves go full screen, no show needed, and stay editable there.
  await page.getByRole('button', { name: 'Enter full screen' }).click()
  await expect.poll(() => page.evaluate(() => document.fullscreenElement?.getAttribute('data-testid'))).toBe('shelf-editor')
  await expect(page.getByRole('button', { name: 'Save shelves' })).toBeVisible()
  await page.getByRole('button', { name: 'Exit full screen' }).click()
  await expect.poll(() => page.evaluate(() => document.fullscreenElement === null)).toBe(true)
  await expect(page.getByRole('button', { name: 'Enter full screen' })).toBeVisible()

  // On air: a win, and the winner types the spot they want.
  const key = await connectLaptop(page, request)
  const res = await request.post('/api/ingest', {
    data: { version: 1, show: { id: SHOW, startedAt: SHOW }, rows: [row(1, '', 'cardguy bought mystery box for $10'), row(2, 'cardguy', 'A1 please')] },
    headers: { Authorization: 'Bearer ' + key },
  })
  expect(res.ok()).toBe(true)

  await page.getByRole('link', { name: 'Shelves' }).click()
  await expect(page.getByTestId('live-wins')).toContainText('is on now and has wins.')

  // The live board: A1 (no count set) says how many winners took it.
  await page.getByRole('button', { name: 'Full-screen board' }).click()
  const board = page.getByRole('dialog', { name: 'Live shelves board' })
  await expect(board.getByRole('group', { name: 'A1: Glow serum, not counted, 1 picked' })).toBeVisible()
  await board.getByRole('button', { name: 'Exit full screen' }).click()
  await expect(board).toHaveCount(0)

  // A product on a spot nobody typed changes no pick: it saves at once.
  await putOn(page, /^A2:/, 'teal', 'TEAL')
  await page.getByRole('button', { name: 'Save shelves' }).click()
  await expect(page.getByTestId('shelf-version')).toHaveText('SAVED · V2')
  await expect(page.getByTestId('picks-moved')).toHaveCount(0)

  // Changing the typed A1 names the pick it changes; going back saves nothing.
  await putOn(page, /^A1:/, 'teal', 'TEAL')
  await page.getByRole('button', { name: 'Save shelves' }).click()
  const dialog = page.getByRole('dialog', { name: 'Change what winners picked?' })
  await expect(dialog.getByTestId('picks-moved').getByRole('listitem')).toHaveText([/^A1\s*Glow serum.*Teal kit$/])
  await expect(dialog).toContainText('A winner typed each of these.')
  await dialog.getByRole('button', { name: 'Go back' }).click()
  await expect(page.getByTestId('shelf-version')).toHaveText('NOT SAVED')

  await page.getByRole('button', { name: 'Save shelves' }).click()
  await page.getByRole('dialog', { name: 'Change what winners picked?' }).getByRole('button', { name: 'Save anyway' }).click()
  await expect(page.getByText('Shelves saved. The show on now uses them too.')).toBeVisible()
  await expect(page.getByTestId('shelf-version')).toHaveText('SAVED · V3')

  // The show on now has the change: its own copy of the shelves says Teal kit on A1.
  const shows = await (await page.request.get('/api/shows')).json()
  const showId = (shows.shows ?? shows)[0].id
  const layout = (await (await page.request.get(`/api/shows/${showId}/shelves`)).json()).layout
  expect(layout.units[0].shelves[0][0]).toMatchObject({ spot: 'A1', code: 'TEAL' })
})
