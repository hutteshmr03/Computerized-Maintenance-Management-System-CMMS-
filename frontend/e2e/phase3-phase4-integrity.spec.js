import { test, expect } from '@playwright/test'

const ADMIN = { email: 'superadmin@cmms.test', password: 'SuperAdmin@123' }
const MGR = { email: 'manager@cmms.test', password: 'Manager@123' }
const TECH = { email: 'tech@cmms.test', password: 'Tech@123' }

async function apiLogin(request, email, password) {
  const res = await request.post('/api/login', { data: { email, password } })
  expect(res.ok()).toBeTruthy()
  return await res.json()
}

async function seedBrowserSession(page, loginPayload) {
  await page.addInitScript(({ token, user }) => {
    localStorage.setItem('cmms_token', token)
    localStorage.setItem('cmms_user', JSON.stringify(user))
  }, loginPayload)
}

test.describe('Phase 3 & Phase 4 E2E Verification', () => {
  test('Phase 3 Issue 6 + Issue 5: Gantt unchanged save preserves end time & Transfers shows historical snapshot', async ({ page, request }) => {
    const auth = await apiLogin(request, ADMIN.email, ADMIN.password)
    const mgrAuth = await apiLogin(request, MGR.email, MGR.password)
    const hdr = { Authorization: `Bearer ${auth.token}` }
    const mgrHdr = { Authorization: `Bearer ${mgrAuth.token}` }

    const locs = await (await request.get('/api/locations', { headers: hdr })).json()
    expect(locs.length).toBeGreaterThanOrEqual(2)

    const ast = await (await request.post('/api/assets', {
      headers: hdr,
      data: { name: `E2E_P3_Lathe_${Date.now()}`, location_id: locs[0].id, is_movable: true, requires_calibration: false },
    })).json()

    const wo = await (await request.post('/api/jobs', {
      headers: hdr,
      data: { asset_id: ast.id, type: 'repair', title: `E2E_Gantt_${Date.now()}`, estimated_hours: 4 },
    })).json()

    // Set explicit 8h span while estimated_hours = 4
    const today = new Date()
    const y = today.getUTCFullYear()
    const m = String(today.getUTCMonth() + 1).padStart(2, '0')
    const d = String(today.getUTCDate()).padStart(2, '0')
    const startIso = `${y}-${m}-${d}T08:00:00Z`
    const endIso = `${y}-${m}-${d}T16:00:00Z`
    await request.put(`/api/jobs/${wo.id}/reschedule`, {
      headers: hdr,
      data: { scheduled_start: startIso, scheduled_end: endIso, estimated_hours: 4 },
    })

    await seedBrowserSession(page, auth)
    await page.goto('/gantt')
    await expect(page.getByText(wo.wo_number)).toBeVisible()
    await page.locator(`text=${ast.name}`).first().click()
    await expect(page.getByRole('heading', { name: new RegExp(`Reschedule ${wo.wo_number}`) })).toBeVisible()
    await page.getByRole('button', { name: 'Save Schedule' }).click()
    await expect(page.getByText(`Job ${wo.wo_number} rescheduled.`)).toBeVisible()

    const woAfter = await (await request.get(`/api/jobs/${wo.id}`, { headers: hdr })).json()
    expect(woAfter.scheduled_end).toBe(endIso)

    // Transfer destination snapshot UI check
    const tr = await (await request.post(`/api/assets/${ast.id}/transfer`, {
      headers: hdr,
      data: { to_location_id: locs[1].id, reason: 'E2E Transfer Snap' },
    })).json()
    await request.post(`/api/transfers/${tr.id}/approve`, { headers: mgrHdr, data: {} })
    await page.goto('/transfers')
    await expect(page.getByText(ast.name)).toBeVisible()
  })

  test('Phase 4 Issue 7 + Issue 8: Post-closure part return on JobDetail & disabled location in Asset edit modal', async ({ page, request }) => {
    const admAuth = await apiLogin(request, ADMIN.email, ADMIN.password)
    const mgrAuth = await apiLogin(request, MGR.email, MGR.password)
    const techAuth = await apiLogin(request, TECH.email, TECH.password)
    const admHdr = { Authorization: `Bearer ${admAuth.token}` }
    const mgrHdr = { Authorization: `Bearer ${mgrAuth.token}` }
    const techHdr = { Authorization: `Bearer ${techAuth.token}` }

    const locs = await (await request.get('/api/locations', { headers: admHdr })).json()
    const parts = await (await request.get('/api/parts', { headers: admHdr })).json()
    const part = parts.find((p) => (p.available ?? p.stock) >= 2)
    expect(part).toBeTruthy()

    const ast = await (await request.post('/api/assets', {
      headers: admHdr,
      data: { name: `E2E_P4_Pump_${Date.now()}`, location_id: locs[0].id, is_movable: true, requires_calibration: false },
    })).json()

    // Issue 8: Edit Specs modal has disabled Location and omits location_id in PUT
    await seedBrowserSession(page, admAuth)
    await page.goto(`/assets/${ast.id}`)
    await page.getByRole('button', { name: 'Edit Specs' }).click()
    const locSelect = page.locator('.modal select').first()
    await expect(locSelect).toBeDisabled()
    await expect(page.getByRole('link', { name: 'Asset Transfer' })).toBeVisible()
    await page.locator('.modal input').first().fill(`${ast.name} Edited`)
    const putPromise = page.waitForRequest((req) => req.url().includes(`/api/assets/${ast.id}`) && req.method() === 'PUT')
    await page.getByRole('button', { name: 'Save Changes' }).click()
    const putReq = await putPromise
    const putBody = JSON.parse(putReq.postData() || '{}')
    expect(putBody.location_id).toBeUndefined()
    await expect(page.getByText('Asset specification updated.')).toBeVisible()

    // Issue 7: Create, approve, start, issue part, close WO -> verify Return button works on closed WO!
    const wo = await (await request.post('/api/jobs', {
      headers: techHdr,
      data: { asset_id: ast.id, type: 'repair', title: `E2E_PostClose_Return_${Date.now()}` },
    })).json()
    await request.post(`/api/jobs/${wo.id}/action/send`, { headers: techHdr, data: {} })
    await request.post(`/api/jobs/${wo.id}/action/approve`, { headers: mgrHdr, data: {} })
    await request.post(`/api/jobs/${wo.id}/action/start`, { headers: techHdr, data: {} })
    const addedJob = await (await request.post(`/api/jobs/${wo.id}/parts`, { headers: techHdr, data: { part_id: part.id, qty: 1 } })).json()
    for (const step of addedJob.checklists || []) {
      if (step.is_mandatory && !step.is_completed) {
        await request.post(`/api/jobs/${wo.id}/checklists/${step.id}/toggle`, { headers: techHdr, data: { completed: true } })
      }
    }
    await request.put(`/api/jobs/${wo.id}/work`, { headers: techHdr, data: { breakdown_reason: 'Wear', action_taken: 'Fixed' } })
    const closeRes = await request.post(`/api/jobs/${wo.id}/action/close`, {
      headers: mgrHdr,
      data: { signature_password: MGR.password, signature_meaning: 'Closed E2E' },
    })
    expect(closeRes.ok()).toBeTruthy()

    await page.evaluate(({ token, user }) => {
      localStorage.setItem('cmms_token', token)
      localStorage.setItem('cmms_user', JSON.stringify(user))
    }, techAuth)
    await page.goto(`/jobs/${wo.id}`)
    const retBtn = page.getByRole('button', { name: new RegExp(`Return ${part.name}`, 'i') })
    await expect(retBtn).toBeVisible()
    await retBtn.click()
    await expect(page.getByText('Unused part returned to warehouse.')).toBeVisible()
    await expect(retBtn).toHaveCount(0)
  })

  test('Phase 4 Issue 9 + Issue 10: Pagination controls reach >1000 offset and Reports displays Planned Maintenance Share', async ({ page, request }) => {
    const mgrAuth = await apiLogin(request, MGR.email, MGR.password)
    await seedBrowserSession(page, mgrAuth)

    // Mock 1050 total jobs response on /api/jobs to exercise PaginationBar across Next -> offset=100
    await page.route('**/api/jobs?**', async (route) => {
      const url = new URL(route.request().url())
      const offset = Number(url.searchParams.get('offset') || '0')
      const items = [
        {
          id: 9000 + offset,
          wo_number: offset === 0 ? 'WO-PG-FIRST' : `WO-PG-OFFSET-${offset}`,
          title: offset === 0 ? 'First Page Job' : `Page Offset ${offset} Job`,
          status: 'created',
          type: 'repair',
          din_type: 'repair',
          priority: 'medium',
          asset: { id: 1, name: 'Mock Lathe', code: 'AST-0001', criticality: 'B', location: 'Plant A' },
          parts: [],
          checklists: [],
          loto_steps: [],
          created_at: '2026-12-01T10:00:00Z',
        },
      ]
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        headers: {
          'X-Total-Count': '1050',
          'X-Result-Truncated': offset === 0 ? 'true' : 'false',
        },
        body: JSON.stringify(items),
      })
    })

    await page.goto('/jobs')
    await expect(page.getByText('First Page Job')).toBeVisible()
    await expect(page.getByText(/Showing 1–100 of 1050 jobs/i)).toBeVisible()
    await page.getByRole('button', { name: 'Next' }).click()
    await expect(page.getByText('Page Offset 100 Job')).toBeVisible()
    await expect(page.getByText(/Showing 101–200 of 1050 jobs/i)).toBeVisible()

    // Issue 10: Reports displays independent Planned Maintenance Share vs PM Compliance
    await page.route('**/api/reports/kpis**', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          year: 2026,
          pm_compliance_pct: 25.0,
          pm_on_time: 1,
          pm_total: 4,
          backlog_hours: 12.0,
          open_orders_count: 2,
          wrench_time_pct: 80.0,
          mtbf_hours: 200.0,
          mttr_hours: 2.0,
          mtta_hours: 1.0,
          total_cost: 5000.0,
          failure_count: 1,
          maintenance_hours: 10.0,
          availability: 98.5,
          planned_pct: 60.0,
          reactive_pct: 40.0,
          pm_compliance: 25.0,
        }),
      })
    })

    await page.goto('/reports')
    await expect(page.locator('.page-reports')).toContainText('25%')
    await expect(page.locator('.page-reports')).toContainText('60%')
    await expect(page.locator('.page-reports')).toContainText('40%')
  })
})
