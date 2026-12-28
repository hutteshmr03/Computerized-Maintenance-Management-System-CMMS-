import { test, expect } from '@playwright/test'

const ADMIN = { email: 'superadmin@cmms.test', password: 'SuperAdmin@123' }
const MANAGER = { email: 'manager@cmms.test', password: 'Manager@123' }
const ENGINEER = { email: 'engineer@cmms.test', password: 'Engineer@123' }
const QUALITY = { email: 'quality@cmms.test', password: 'Quality@123' }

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

test.describe('Four workflow integrity UI verification', () => {
  test('SOP revision keeps v1.0 approved and prevents duplicate New Rev while draft exists', async ({ browser, request }) => {
    const { token: engToken } = await apiLogin(request, ENGINEER)
    const { token: mgrToken } = await apiLogin(request, MANAGER)
    const engHeaders = { Authorization: `Bearer ${engToken}` }
    const mgrHeaders = { Authorization: `Bearer ${mgrToken}` }

    const code = `SOP-UI-${Date.now().toString().slice(-6)}`
    const cRes = await request.post('/api/sops', {
      headers: engHeaders,
      data: { sop_code: code, title: 'UI SOP Revision Check', version: '1.0', procedure_steps: ['Check'] },
    })
    expect(cRes.ok()).toBe(true)
    const sop = await cRes.json()
    expect(
      (
        await request.post(`/api/sops/${sop.id}/action/approve`, {
          headers: mgrHeaders,
          data: { signature_password: MANAGER.password, signature_meaning: 'Approve v1.0', content_rev: sop.content_rev || 1 },
        })
      ).ok(),
    ).toBe(true)

    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const page = await ctx.newPage()
    await uiLogin(page, ENGINEER)
    await page.goto('/documents', { waitUntil: 'networkidle' })
    await page.getByRole('button', { name: /SOP Management/i }).click()

    const row = page.locator('tr', { hasText: code })
    await expect(row).toContainText('v1.0')
    await expect(row).toContainText('Approved')

    await row.getByRole('button', { name: 'New Rev' }).click()
    await expect(row).toContainText('v1.0')
    await expect(row).toContainText('Approved')
    await expect(row).toContainText('v1.1 Draft / Review')
    // Duplicate New Rev button must NOT appear while draft revision exists
    await expect(row.getByRole('button', { name: 'New Rev' })).toHaveCount(0)

    // Author can edit the working draft revision without affecting the active v1.0 SOP
    await row.getByRole('button', { name: 'Edit Draft' }).click()
    const editModal = page.locator('.modal, [role="dialog"]').last()
    await editModal.locator('input').first().fill('UI SOP Revision Check — Updated v1.1')
    await editModal.locator('textarea').fill('Step 1: Verify zero energy\nStep 2: Apply lock')
    await editModal.getByRole('button', { name: 'Save Draft Changes' }).click()
    await expect(row).toContainText('UI SOP Revision Check')
    await row.getByRole('button', { name: 'View Steps' }).click()
    const viewModal = page.locator('.modal, [role="dialog"]').last()
    await expect(viewModal).toContainText('Current Approved Version')
    await expect(viewModal).toContainText('Draft Revision Pending Approval')
    await expect(viewModal).toContainText('UI SOP Revision Check — Updated v1.1')
    await expect(viewModal).toContainText('Verify zero energy')
    await viewModal.getByRole('button', { name: 'Close' }).last().click()

    await ctx.close()

    // Quality rejects v1.1 -> v1.0 stays approved
    const { token: qaToken } = await apiLogin(request, QUALITY)
    const sopsNow = await (await request.get('/api/sops', { headers: { Authorization: `Bearer ${qaToken}` } })).json()
    const rowJson = sopsNow.find((x) => x.sop_code === code)
    expect(rowJson.status).toBe('approved')
    expect(rowJson.version).toBe('1.0')
    expect(rowJson.title).toBe('UI SOP Revision Check')
    expect(rowJson.pending_revision.status).toBe('draft')
    expect(rowJson.pending_revision.title).toBe('UI SOP Revision Check — Updated v1.1')
  })

  test('Jobs Open and Assigned to Me filters include planned and review statuses', async ({ browser, request }) => {
    const { token: adminToken } = await apiLogin(request, ADMIN)
    const { token: mgrToken } = await apiLogin(request, MANAGER)
    const { token: engToken } = await apiLogin(request, ENGINEER)
    const adminHeaders = { Authorization: `Bearer ${adminToken}` }
    const mgrHeaders = { Authorization: `Bearer ${mgrToken}` }
    const engHeaders = { Authorization: `Bearer ${engToken}` }

    const mgrMe = await (await request.get('/api/me', { headers: mgrHeaders })).json()
    const locs = await (await request.get('/api/locations', { headers: adminHeaders })).json()

    const makeAsset = async (suffix) => {
      const r = await request.post('/api/assets', {
        headers: adminHeaders,
        data: { name: `OpenFilter ${suffix}`, category: 'CNC', location_id: locs[0].id, criticality: 'B', requires_calibration: false },
      })
      return r.json()
    }

    const aPlanned = await makeAsset('Planned')
    const aReview = await makeAsset('Review')
    const plannedTitle = `PlannedFilterWO-${Date.now()}`
    const reviewTitle = `ReviewFilterWO-${Date.now()}`

    const jPlanned = await (
      await request.post('/api/jobs', {
        headers: engHeaders,
        data: { asset_id: aPlanned.id, type: 'repair', title: plannedTitle, priority: 'medium', assigned_to: mgrMe.id, loto_required: false },
      })
    ).json()
    await request.post(`/api/jobs/${jPlanned.id}/action/plan`, { headers: mgrHeaders, data: { assigned_to: mgrMe.id } })

    const jReview = await (
      await request.post('/api/jobs', {
        headers: engHeaders,
        data: { asset_id: aReview.id, type: 'inspection', din_type: 'inspection', title: reviewTitle, priority: 'medium', assigned_to: mgrMe.id, loto_required: false },
      })
    ).json()
    for (const st of jReview.checklists || []) {
      await request.post(`/api/jobs/${jReview.id}/checklists/${st.id}/toggle`, { headers: engHeaders, data: { completed: true } })
    }
    await request.post(`/api/jobs/${jReview.id}/action/send`, { headers: engHeaders, data: {} })
    await request.post(`/api/jobs/${jReview.id}/action/approve`, { headers: mgrHeaders, data: {} })
    await request.post(`/api/jobs/${jReview.id}/action/start`, { headers: mgrHeaders, data: {} })
    await request.post(`/api/jobs/${jReview.id}/action/review`, { headers: mgrHeaders, data: {} })

    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const page = await ctx.newPage()
    await uiLogin(page, MANAGER)
    await page.goto('/jobs', { waitUntil: 'networkidle' })

    // Open filter (default) shows both planned and review WOs
    await expect(page.getByText(plannedTitle)).toBeVisible()
    await expect(page.getByText(reviewTitle)).toBeVisible()

    // Assigned to me filter also shows both planned and review WOs
    await page.getByRole('button', { name: 'Assigned to me' }).click()
    await expect(page.getByText(plannedTitle)).toBeVisible()
    await expect(page.getByText(reviewTitle)).toBeVisible()

    await ctx.close()
  })
})
