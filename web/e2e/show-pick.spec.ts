import { expect, test, type Page } from '@playwright/test'
import { connectLaptop } from './laptop'

const PW = 'correct-horse-battery'
const run = Date.now().toString(36)
const SHOW = new Date().toISOString()

async function signup(page: Page) {
  await page.goto('/signup')
  await page.getByLabel('Shop name').fill(`Pick ${run}`)
  await page.getByLabel('Your name').fill('Olive Owner')
  await page.getByLabel('Email').fill(`pick-${run}@shop.test`)
  await page.getByLabel('Password (10+ characters)').fill(PW)
  await page.getByLabel('I have read and accept the Sales Ops License and Data Terms').check()
  await page.getByRole('button', { name: 'Create shop' }).click()
  await expect(page).toHaveURL(/\/app$/)
}

function row(seq: number, username: string, body: string) {
  return {
    id: (seq + 0x2000).toString(16).padStart(16, '0'),
    showId: SHOW,
    username,
    body,
    rawText: `${username} ${body}`.trim(),
    capturedAt: new Date(Date.parse(SHOW) + seq * 1000).toISOString(),
    seq,
  }
}

test("a win waiting for its product is named from the show page, with the winner's chat in view", async ({ page, request }) => {
  await signup(page)
  // The product shares no word with the lot's title, so the test AI leaves the lot to a person.
  await page.getByRole('link', { name: 'Products' }).click()
  await page.getByLabel('Product name').fill('Glow serum')
  await page.getByLabel('SKU code (optional)').fill('GLOW')
  await page.getByRole('button', { name: 'Add product' }).click()
  await expect(page.getByText('Glow serum').first()).toBeVisible()

  const key = await connectLaptop(page, request)
  const batch = {
    version: 1,
    show: { id: SHOW, startedAt: SHOW },
    rows: [row(1, '', 'cardguy bought mystery box for $10'), row(2, 'cardguy', 'the pink bottle please')],
  }
  const res = await request.post('/api/ingest', { data: batch, headers: { Authorization: 'Bearer ' + key } })
  expect(res.ok()).toBe(true)

  await page.getByRole('link', { name: /^Shows/ }).click()
  await page.getByRole('link', { name: /show|\d{4}/ }).first().click()
  const sales = page.getByTestId('sales')
  const pill = sales.getByRole('button', { name: 'needs a decision · choose product' })
  await expect(pill).toBeVisible()
  await pill.click()

  // The winner's own line is in the dialog, beside the product box.
  const dialog = page.getByRole('dialog')
  await expect(dialog.locator('.chat-line.hit')).toContainText('the pink bottle please')
  await dialog.getByRole('combobox').fill('glow')
  await page.getByRole('option', { name: /GLOW/ }).click()
  await dialog.getByTestId('use-product').click()

  await expect(page.getByTestId('product-named')).toContainText("Glow serum set for cardguy's")
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(sales.locator('tr', { hasText: 'cardguy' })).toContainText('Glow serum')
  await expect(sales.getByRole('button', { name: /choose product/ })).toHaveCount(0)
})
