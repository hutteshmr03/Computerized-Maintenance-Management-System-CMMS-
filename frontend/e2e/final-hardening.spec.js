import { test, expect } from '@playwright/test'

const ADMIN = { email: 'superadmin@cmms.test', password: 'SuperAdmin@123' }
const MANAGER = { email: 'manager@cmms.test', password: 'Manager@123' }
const ENGINEER = { email: 'engineer@cmms.test', password: 'Engineer@123' }
const QUALITY = { email: 'quality@cmms.test', password: 'Quality@123' }
const PLANT_HEAD = { email: 'planthead@cmms.test', password: 'PlantHead@123' }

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

test.describe('Final hardening UI checks', () => {
  test('Cross-tab logout, mid-flush user change, SOP reject required reason, Asset OEE edit, and schedule Delete visibility', async ({ browser, request }) => {
    const { token: engToken, user: engUser } = await apiLogin(request, ENGINEER)
    const { token: adminToken } = await apiLogin(request, ADMIN)
    const { token: mgrToken, user: mgrUser } = await apiLogin(request, MANAGER)
    const { token: phToken } = await apiLogin(request, PLANT_HEAD)
    const engHeaders = { Authorization: `Bearer ${engToken}` }
    const adminHeaders = { Authorization: `Bearer ${adminToken}` }
    const mgrHeaders = { Authorization: `Bearer ${mgrToken}` }
    const phHeaders = { Authorization: `Bearer ${phToken}` }

    // 1. SOP Reject modal requires non-empty reason + Cross-tab logout clears queue + Mid-flush switch stops & preserves
    const code = `SOP-HREJ-${Date.now().toString().slice(-6)}`
    const sopRes = await request.post('/api/sops', {
      headers: engHeaders,
      data: { sop_code: code, title: 'UI Reject Reason Required', version: '1.0', procedure_steps: ['Step 1'] },
    })
    expect(sopRes.ok()).toBe(true)

    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const page = await ctx.newPage()
    await uiLogin(page, QUALITY)
    await page.goto('/documents', { waitUntil: 'networkidle' })
    await page.getByRole('button', { name: /SOP Management/i }).click()

    const row = page.locator('tr', { hasText: code })
    await row.getByRole('button', { name: 'Reject' }).click()
    const rejModal = page.locator('.modal, [role="dialog"]').last()
    await expect(rejModal).toContainText('Rejection Reason *')
    await rejModal.getByRole('button', { name: 'Confirm Reject' }).click()
    await expect(rejModal).toBeVisible()
    await rejModal.locator('textarea').fill('Incomplete safety section')
    await rejModal.getByRole('button', { name: 'Confirm Reject' }).click()
    await expect(row).toContainText('Rejected')
    await expect(row).toContainText('Incomplete safety section')

    // Stale SOP approve/reject from UI sends content_rev and handles 409 with server toast + refresh
    const staleCode = `SOP-UICREV-${Date.now().toString().slice(-6)}`
    const staleSop = await (await request.post('/api/sops', {
      headers: engHeaders,
      data: { sop_code: staleCode, title: 'UI ContentRev v1', version: '1.0', procedure_steps: ['S1'] },
    })).json()
    await page.reload({ waitUntil: 'networkidle' })
    await page.getByRole('button', { name: /SOP Management/i }).click()
    const staleRow = page.locator('tr', { hasText: staleCode })
    await expect(staleRow).toBeVisible()
    // Edit in background AFTER Quality opened the page -> DB now has content_rev=2 while page has 1
    await request.put(`/api/sops/${staleSop.id}`, {
      headers: engHeaders,
      data: { title: 'UI ContentRev v2 Unseen' },
    })
    const sentActionBodies = []
    page.on('request', (req) => {
      if (req.method() === 'POST' && req.url().includes(`/api/sops/${staleSop.id}/action/`)) {
        try { sentActionBodies.push(req.postDataJSON()) } catch {}
      }
    })
    await staleRow.getByRole('button', { name: 'Approve' }).click()
    const signModal = page.locator('.modal, [role="dialog"]').last()
    await signModal.getByPlaceholder('Re-enter your login password').fill(QUALITY.password)
    await signModal.getByRole('button', { name: 'Approve & Sign SOP' }).click()
    await expect(page.locator('.toast', { hasText: 'This SOP was changed since you opened it. Review the latest version and try again.' })).toBeVisible({ timeout: 10000 })
    expect(sentActionBodies[0]?.content_rev).toBe(1)
    await expect(page.locator('tr', { hasText: staleCode })).toContainText('UI ContentRev v2 Unseen')

    // Intermediate contributor hides Approve button, displays "Peer approval req.", and keeps Reject visible
    const cCode = `SOP-UICONTR-${Date.now().toString().slice(-6)}`
    const cSop = await (await request.post('/api/sops', {
      headers: engHeaders,
      data: { sop_code: cCode, title: 'Contributor UI Hide', version: '1.0', procedure_steps: ['S1'] },
    })).json()
    await request.put(`/api/sops/${cSop.id}`, {
      headers: { Authorization: `Bearer ${(await apiLogin(request, QUALITY)).token}` },
      data: { title: 'Quality Intermediate Edit' },
    })
    await request.put(`/api/sops/${cSop.id}`, {
      headers: mgrHeaders,
      data: { title: 'Manager Subsequent Edit' },
    })
    await page.reload({ waitUntil: 'networkidle' })
    await page.getByRole('button', { name: /SOP Management/i }).click()
    const contribRow = page.locator('tr', { hasText: cCode })
    await expect(contribRow).toBeVisible()
    await expect(contribRow.getByRole('button', { name: 'Approve' })).toHaveCount(0)
    await expect(contribRow).toContainText('Peer approval req.')
    await expect(contribRow.getByRole('button', { name: 'Reject' })).toHaveCount(1)
    await contribRow.getByRole('button', { name: 'View Steps' }).click()
    const viewM = page.locator('.modal, [role="dialog"]').last()
    await expect(viewM.getByRole('button', { name: /Approve/ })).toHaveCount(0)
    await expect(viewM).toContainText('Peer approval req.')
    await expect(viewM.getByRole('button', { name: /Reject SOP/ })).toHaveCount(1)
    await viewM.getByRole('button', { name: 'Close' }).last().click()

    // Cross-tab logout via storage event clears cmms_offline_queue
    await page.evaluate(() => {
      localStorage.setItem('cmms_offline_queue', JSON.stringify([{ id: 'act_1', method: 'PUT', url: '/api/jobs/1/work', body: {}, user_id: 9 }]))
      localStorage.removeItem('cmms_last_user_id')
      localStorage.removeItem('cmms_token')
      window.dispatchEvent(new StorageEvent('storage', { key: 'cmms_last_user_id', newValue: null }))
    })
    const qAfter = await page.evaluate(() => JSON.parse(localStorage.getItem('cmms_offline_queue') || '[]'))
    expect(qAfter).toEqual([])
    await ctx.close()

    // Mid-flush user change check & X-Offline-User-Id header check
    const locs = await (await request.get('/api/locations', { headers: adminHeaders })).json()
    const asset = await (await request.post('/api/assets', {
      headers: adminHeaders,
      data: { name: `FlushGuard ${Date.now()}`, location_id: locs[0].id, requires_calibration: false },
    })).json()
    const job = await (await request.post('/api/jobs', {
      headers: engHeaders,
      data: { asset_id: asset.id, type: 'repair', title: 'Flush Guard WO', priority: 'medium', loto_required: false },
    })).json()
    await request.post(`/api/jobs/${job.id}/action/send`, { headers: engHeaders, data: {} })
    await request.post(`/api/jobs/${job.id}/action/approve`, { headers: mgrHeaders, data: {} })
    await request.post(`/api/jobs/${job.id}/action/start`, { headers: engHeaders, data: {} })

    const ctxFlush = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const pageFlush = await ctxFlush.newPage()
    await uiLogin(pageFlush, ENGINEER)
    const sentOfflineHeaders = []
    await pageFlush.route(`**/api/jobs/${job.id}/work`, async (route) => {
      sentOfflineHeaders.push(route.request().headers()['x-offline-user-id'] || null)
      // Simulate another tab/flow switching cmms_user_id + cmms_token to Manager after item 1 is sent
      await pageFlush.evaluate(({ mToken, mId }) => {
        localStorage.setItem('cmms_token', mToken)
        localStorage.setItem('cmms_user_id', String(mId))
      }, { mToken: mgrToken, mId: mgrUser.id })
      await route.continue()
    })
    await pageFlush.evaluate(({ jId, eId }) => {
      localStorage.setItem('cmms_offline_queue', JSON.stringify([
        { id: 'act_first', method: 'PUT', url: `/api/jobs/${jId}/work`, body: { action_taken: 'First item' }, user_id: eId },
        { id: 'act_second', method: 'PUT', url: `/api/jobs/${jId}/work`, body: { action_taken: 'Second must stop' }, user_id: eId },
      ]))
    }, { jId: job.id, eId: engUser.id })
    await pageFlush.evaluate(() => window.dispatchEvent(new Event('cmms_queue_change')))
    await expect(pageFlush.locator('.toast', { hasText: 'Offline changes from a different user were discarded.' })).toBeVisible({ timeout: 10000 })
    const preserved = await pageFlush.evaluate(() => JSON.parse(localStorage.getItem('cmms_offline_queue') || '[]'))
    expect(sentOfflineHeaders).toEqual([String(engUser.id)])
    expect(preserved.some((x) => x.id === 'act_second')).toBe(true)
    await ctxFlush.close()

    // 2. Edit Asset OEE fields in AssetDetail and verify OEE report row
    const ctxOee = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const pageOee = await ctxOee.newPage()
    await uiLogin(pageOee, ADMIN)
    await pageOee.goto(`/assets/${asset.id}`, { waitUntil: 'networkidle' })
    await pageOee.getByRole('button', { name: 'Edit Specs' }).click()
    const editModal = pageOee.locator('.modal, [role="dialog"]').last()
    await editModal.getByPlaceholder('94.0 (assumed)').fill('87.5')
    await editModal.getByPlaceholder('98.5 (assumed)').fill('99.0')
    await editModal.getByRole('button', { name: 'Save Changes' }).click()
    await expect(pageOee.locator('.toast', { hasText: 'Asset specification updated.' })).toBeVisible()
    await ctxOee.close()

    const oeeRes = await (await request.get('/api/reports/oee', { headers: adminHeaders })).json()
    const aRow = oeeRes.find((r) => r.asset_id === asset.id)
    expect(aRow.performance_pct).toBe(87.5)
    expect(aRow.quality_pct).toBe(99.0)
    expect(aRow.performance_quality_basis).toBe('recorded')

    // 3. Reports schedule Delete button visible only to creator or admin/super_admin
    const sMgr = await (await request.post('/api/reports/schedule-email', {
      headers: mgrHeaders,
      data: { email: `mgr-${Date.now()}@cmms.test`, frequency: 'weekly', report_type: 'breakdown' },
    })).json()
    const sPh = await (await request.post('/api/reports/schedule-email', {
      headers: phHeaders,
      data: { email: `ph-${Date.now()}@cmms.test`, frequency: 'weekly', report_type: 'oee' },
    })).json()

    const ctxMgr = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const pageMgr = await ctxMgr.newPage()
    await uiLogin(pageMgr, MANAGER)
    await pageMgr.goto('/reports', { waitUntil: 'networkidle' })
    await pageMgr.getByRole('button', { name: 'Schedule Email Report' }).click()
    const schedModal = pageMgr.locator('.modal, [role="dialog"]').last()
    const mgrRow = schedModal.locator('.stack > div', { hasText: sMgr.recipient_email })
    await expect(mgrRow.getByRole('button', { name: 'Delete' })).toHaveCount(1)
    const phRow = schedModal.locator('.stack > div', { hasText: sPh.recipient_email })
    await expect(phRow.getByRole('button', { name: 'Delete' })).toHaveCount(0)
    await ctxMgr.close()

    // Admin sees Delete button on schedules created by others
    const ctxAdm = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const pageAdm = await ctxAdm.newPage()
    await uiLogin(pageAdm, ADMIN)
    await pageAdm.goto('/reports', { waitUntil: 'networkidle' })
    await pageAdm.getByRole('button', { name: 'Schedule Email Report' }).click()
    const admModal = pageAdm.locator('.modal, [role="dialog"]').last()
    await expect(admModal.locator('.stack > div', { hasText: sMgr.recipient_email }).getByRole('button', { name: 'Delete' })).toHaveCount(1)
    await expect(admModal.locator('.stack > div', { hasText: sPh.recipient_email }).getByRole('button', { name: 'Delete' })).toHaveCount(1)
    await ctxAdm.close()

    await request.delete(`/api/reports/schedules/${sMgr.id}`, { headers: adminHeaders })
    await request.delete(`/api/reports/schedules/${sPh.id}`, { headers: adminHeaders })
  })

  test('SOP Approve and Reject pin opened content_rev and close with toast if live list reloads with newer revision', async ({ browser, request }) => {
    const { token: engToken } = await apiLogin(request, ENGINEER)
    const engHeaders = { Authorization: `Bearer ${engToken}` }

    // 1. Approve modal: live reload from N -> N+1 closes modal with toast and sends no approve request; clean submit carries N
    const approveCode = `SOP-PIN-APP-${Date.now().toString().slice(-6)}`
    const appSop = await (
      await request.post('/api/sops', {
        headers: engHeaders,
        data: { sop_code: approveCode, title: 'Pinned Approve Rev 1', version: '1.0', procedure_steps: ['Step 1'] },
      })
    ).json()
    expect(appSop.content_rev).toBe(1)

    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const page = await ctx.newPage()
    await uiLogin(page, QUALITY)
    await page.goto('/documents', { waitUntil: 'networkidle' })
    await page.getByRole('button', { name: /SOP Management/i }).click()

    const approveSent = []
    page.on('request', (req) => {
      if (req.method() === 'POST' && req.url().includes(`/api/sops/${appSop.id}/action/approve`)) {
        try { approveSent.push(req.postDataJSON()) } catch {}
      }
    })

    const appRow = page.locator('tr', { hasText: approveCode })
    await appRow.getByRole('button', { name: 'Approve' }).click()
    const signModal = page.locator('.modal, [role="dialog"]', { hasText: `Approve Controlled SOP — ${approveCode}` })
    await expect(signModal).toBeVisible()

    // Change SOP via API from rev 1 -> rev 2 while Approve modal is open, then trigger list reload
    const appUpdated = await (
      await request.put(`/api/sops/${appSop.id}`, {
        headers: engHeaders,
        data: { title: 'Pinned Approve Rev 2' },
      })
    ).json()
    expect(appUpdated.content_rev).toBe(2)

    await Promise.all([
      page.waitForResponse((res) => res.url().includes('/api/sops') && res.request().method() === 'GET' && res.status() === 200),
      page.evaluate(() => window.dispatchEvent(new Event('focus'))),
    ])

    await expect(signModal).toHaveCount(0)
    await expect(page.locator('.toast', { hasText: 'This SOP was changed since you opened it. Review the latest version and try again.' }).last()).toBeVisible({ timeout: 10000 })
    expect(approveSent).toHaveLength(0)
    await expect(page.locator('tr', { hasText: approveCode })).toContainText('Pinned Approve Rev 2')

    // Re-open Approve on rev 2 with no changes and submit -> payload carries content_rev=2 and succeeds
    await page.locator('tr', { hasText: approveCode }).getByRole('button', { name: 'Approve' }).click()
    const signModal2 = page.locator('.modal, [role="dialog"]', { hasText: `Approve Controlled SOP — ${approveCode}` })
    await signModal2.getByPlaceholder('Re-enter your login password').fill(QUALITY.password)
    const [appOkRes] = await Promise.all([
      page.waitForResponse((res) => res.url().includes(`/api/sops/${appSop.id}/action/approve`) && res.request().method() === 'POST'),
      signModal2.getByRole('button', { name: 'Approve & Sign SOP' }).click(),
    ])
    expect(appOkRes.status()).toBe(200)
    expect(approveSent).toHaveLength(1)
    expect(approveSent[0]?.content_rev).toBe(2)
    await expect(page.locator('tr', { hasText: approveCode })).toContainText('Approved')

    // 2. Reject modal (opened from View Steps): live reload from N -> N+1 closes Reject modal with toast and sends no reject request; clean submit carries N+1
    const rejectCode = `SOP-PIN-REJ-${Date.now().toString().slice(-6)}`
    const rejSop = await (
      await request.post('/api/sops', {
        headers: engHeaders,
        data: { sop_code: rejectCode, title: 'Pinned Reject Rev 1', version: '1.0', procedure_steps: ['Step 1'] },
      })
    ).json()
    expect(rejSop.content_rev).toBe(1)

    await Promise.all([
      page.waitForResponse((res) => res.url().includes('/api/sops') && res.request().method() === 'GET' && res.status() === 200),
      page.evaluate(() => window.dispatchEvent(new Event('focus'))),
    ])

    const rejectSent = []
    page.on('request', (req) => {
      if (req.method() === 'POST' && req.url().includes(`/api/sops/${rejSop.id}/action/reject`)) {
        try { rejectSent.push(req.postDataJSON()) } catch {}
      }
    })

    const rejRow = page.locator('tr', { hasText: rejectCode })
    await rejRow.getByRole('button', { name: 'View Steps' }).click()
    const viewModal = page.locator('.modal, [role="dialog"]', { hasText: `${rejectCode} (v1.0)` })
    await expect(viewModal).toBeVisible()
    await viewModal.getByRole('button', { name: 'Reject SOP' }).click()
    const rejModal = page.locator('.modal, [role="dialog"]', { hasText: `Reject SOP — ${rejectCode}` })
    await expect(rejModal).toBeVisible()

    // Change SOP via API from rev 1 -> rev 2 while Reject modal is open, then trigger list reload
    const rejUpdated = await (
      await request.put(`/api/sops/${rejSop.id}`, {
        headers: engHeaders,
        data: { title: 'Pinned Reject Rev 2' },
      })
    ).json()
    expect(rejUpdated.content_rev).toBe(2)

    await Promise.all([
      page.waitForResponse((res) => res.url().includes('/api/sops') && res.request().method() === 'GET' && res.status() === 200),
      page.evaluate(() => window.dispatchEvent(new Event('focus'))),
    ])

    await expect(rejModal).toHaveCount(0)
    await expect(page.locator('.toast', { hasText: 'This SOP was changed since you opened it. Review the latest version and try again.' }).last()).toBeVisible({ timeout: 10000 })
    expect(rejectSent).toHaveLength(0)
    // View Steps modal stays open and auto-updates to Rev 2
    await expect(page.locator('.modal, [role="dialog"]', { hasText: 'Pinned Reject Rev 2' })).toBeVisible()

    // Open Reject from the updated View Steps modal (rev 2) and submit with no change -> payload carries content_rev=2 and succeeds
    await page.locator('.modal, [role="dialog"]', { hasText: 'Pinned Reject Rev 2' }).getByRole('button', { name: 'Reject SOP' }).click()
    const rejModal2 = page.locator('.modal, [role="dialog"]', { hasText: `Reject SOP — ${rejectCode}` })
    await rejModal2.locator('textarea').fill('Verified rejection on latest rev 2')
    const [rejOkRes] = await Promise.all([
      page.waitForResponse((res) => res.url().includes(`/api/sops/${rejSop.id}/action/reject`) && res.request().method() === 'POST'),
      rejModal2.getByRole('button', { name: 'Confirm Reject' }).click(),
    ])
    expect(rejOkRes.status()).toBe(200)
    expect(rejectSent).toHaveLength(1)
    expect(rejectSent[0]?.content_rev).toBe(2)
    await expect(page.locator('tr', { hasText: rejectCode })).toContainText('Rejected')

    // 3. Edit Draft modal: pins content_rev on open and shows 409 conflict message if modified concurrently
    const editCode = `SOP-PIN-EDIT-${Date.now().toString().slice(-6)}`
    const editSop = await (
      await request.post('/api/sops', {
        headers: engHeaders,
        data: { sop_code: editCode, title: 'Pinned Edit Rev 1', version: '1.0', procedure_steps: ['Step 1'] },
      })
    ).json()
    expect(editSop.content_rev).toBe(1)

    await Promise.all([
      page.waitForResponse((res) => res.url().includes('/api/sops') && res.request().method() === 'GET' && res.status() === 200),
      page.evaluate(() => window.dispatchEvent(new Event('focus'))),
    ])

    const editPayloads = []
    page.on('request', (req) => {
      if (req.method() === 'PUT' && req.url().includes(`/api/sops/${editSop.id}`)) {
        try { editPayloads.push(req.postDataJSON()) } catch {}
      }
    })

    await page.locator('tr', { hasText: editCode }).getByRole('button', { name: 'Edit Draft' }).click()
    const editModal = page.locator('.modal, [role="dialog"]', { hasText: `Edit Draft — ${editCode}` })
    await expect(editModal).toBeVisible()

    // Another user edits via API while Edit Draft modal is open (content_rev advances 1 -> 2)
    const { token: mgrToken } = await apiLogin(request, MANAGER)
    await request.put(`/api/sops/${editSop.id}`, {
      headers: { Authorization: `Bearer ${mgrToken}` },
      data: { title: 'Concurrent Server Edit Rev 2' },
    })

    await editModal.locator('input').first().fill('Stale Client Edit')
    const [editRes] = await Promise.all([
      page.waitForResponse((res) => res.url().includes(`/api/sops/${editSop.id}`) && res.request().method() === 'PUT'),
      editModal.getByRole('button', { name: 'Save Draft Changes' }).click(),
    ])
    expect(editRes.status()).toBe(409)
    expect(editPayloads[0]?.content_rev).toBe(1)
    await expect(editModal).toContainText('This SOP was changed by someone else. Reload and try again.')
    await editModal.getByRole('button', { name: 'Cancel' }).click()

    await ctx.close()
  })
})
