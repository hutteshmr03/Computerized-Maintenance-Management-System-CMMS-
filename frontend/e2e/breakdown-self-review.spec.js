import { test, expect } from '@playwright/test'

const MANAGER = { email: 'manager@cmms.test', password: 'Manager@123' }
const ENGINEER = { email: 'engineer@cmms.test', password: 'Engineer@123' }
const ADMIN = { email: 'superadmin@cmms.test', password: 'SuperAdmin@123' }

async function apiLogin(request, creds) {
  const res = await request.post('/api/login', { data: creds })
  expect(res.ok()).toBe(true)
  return res.json()
}

async function uiLogin(page, creds) {
  await page.goto('/login', { waitUntil: 'networkidle' })
  await page.fill('input[type="email"], input[name="email"]', creds.email)
  await page.fill('input[type="password"]', creds.password)
  await Promise.all([
    page.waitForURL((u) => !u.pathname.endsWith('/login'), { timeout: 15000 }),
    page.click('button[type="submit"]'),
  ])
  await page.waitForLoadState('networkidle')
}

async function createIsolatedAsset(request, adminToken, name) {
  const headers = { Authorization: `Bearer ${adminToken}` }
  const locsRes = await request.get('/api/locations', { headers })
  expect(locsRes.ok()).toBe(true)
  const locs = await locsRes.json()
  const res = await request.post('/api/assets', {
    headers,
    data: {
      name,
      category: 'Pump',
      location_id: locs[0].id,
      criticality: 'B',
      requires_calibration: false,
    },
  })
  expect(res.ok()).toBe(true)
  return res.json()
}

test.describe('Breakdown request separation of duties', () => {
  test('creator sees View Details read-only on /breakdowns and /requests; peer reviewer sees Review & Convert', async ({ browser, request }) => {
    const { token: adminToken } = await apiLogin(request, ADMIN)
    const { token: mgrToken } = await apiLogin(request, MANAGER)
    const asset = await createIsolatedAsset(request, adminToken, `SoD UI Asset ${Date.now()}`)
    const reqTitle = `Self Review Guard Fault ${Date.now()}`

    // Manager creates breakdown request
    const createRes = await request.post('/api/requests', {
      headers: { Authorization: `Bearer ${mgrToken}` },
      data: {
        asset_id: asset.id,
        title: reqTitle,
        description: 'Created by Anita Manager for SoD UI verification',
        category: 'breakdown',
        severity: 'high',
        machine_stopped: true,
      },
    })
    expect(createRes.ok(), `POST /api/requests failed: ${createRes.status()}`).toBe(true)
    const createdReq = await createRes.json()

    // 1. Creator (Anita Manager) checks both /breakdowns and /requests
    const mgrCtx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const mgrPage = await mgrCtx.newPage()
    await uiLogin(mgrPage, MANAGER)

    for (const path of ['/breakdowns', '/requests']) {
      await mgrPage.goto(path, { waitUntil: 'networkidle' })
      const row = mgrPage.locator('tbody tr', { hasText: createdReq.req_number })
      await expect(row).toBeVisible({ timeout: 10000 })
      await expect(row.getByRole('button', { name: 'View Details' })).toBeVisible()
      await expect(row.getByRole('button', { name: 'Review & Convert' })).toHaveCount(0)

      await row.getByRole('button', { name: 'View Details' }).click()
      const modal = mgrPage.locator('.modal[role="dialog"]')
      await expect(modal).toBeVisible()
      await expect(modal).toContainText(createdReq.req_number)
      await expect(modal).toContainText(reqTitle)
      await expect(modal.getByText('Manager Review — Convert to Work Order')).toHaveCount(0)
      await expect(modal.getByRole('button', { name: /Approve & Create Work Order/ })).toHaveCount(0)
      await expect(modal.getByRole('button', { name: 'Reject / Duplicate' })).toHaveCount(0)
      await modal.locator('button.bt', { hasText: 'Close' }).click()
      await expect(modal).toHaveCount(0)
    }
    await mgrCtx.close()

    // 2. Eligible reviewer (Kiran Engineer) checks /breakdowns and /requests, converts via UI
    const engCtx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const engPage = await engCtx.newPage()
    await uiLogin(engPage, ENGINEER)

    await engPage.goto('/requests', { waitUntil: 'networkidle' })
    const reqRowStandalone = engPage.locator('tbody tr', { hasText: createdReq.req_number })
    await expect(reqRowStandalone.getByRole('button', { name: 'Review & Convert' })).toBeVisible()

    await engPage.goto('/breakdowns', { waitUntil: 'networkidle' })
    const reqRowEmbedded = engPage.locator('tbody tr', { hasText: createdReq.req_number })
    await expect(reqRowEmbedded.getByRole('button', { name: 'Review & Convert' })).toBeVisible()

    await reqRowEmbedded.getByRole('button', { name: 'Review & Convert' }).click()
    const reviewModal = engPage.locator('.modal[role="dialog"]')
    await expect(reviewModal).toBeVisible()
    await expect(reviewModal.getByText('Manager Review — Convert to Work Order')).toBeVisible()
    await expect(reviewModal.getByRole('button', { name: /Approve & Create Work Order/ })).toBeVisible()
    await expect(reviewModal.getByRole('button', { name: 'Reject / Duplicate' })).toBeVisible()

    await Promise.all([
      engPage.waitForURL(/\/jobs\/\d+/, { timeout: 15000 }),
      reviewModal.getByRole('button', { name: /Approve & Create Work Order/ }).click(),
    ])
    // Converted work order must start in Created (never auto-approved)
    await expect(engPage.getByText('Created', { exact: true }).first()).toBeVisible()
    await engCtx.close()
  })
})
