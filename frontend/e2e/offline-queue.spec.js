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

async function createTestAsset(request, adminToken, name) {
  const headers = { Authorization: `Bearer ${adminToken}` }
  const locsRes = await request.get('/api/locations', { headers })
  expect(locsRes.ok()).toBe(true)
  const locs = await locsRes.json()
  expect(locs.length).toBeGreaterThan(0)
  const assetRes = await request.post('/api/assets', {
    headers,
    data: {
      name,
      category: 'Pump',
      location_id: locs[0].id,
      criticality: 'B',
      requires_calibration: false,
    },
  })
  expect(assetRes.ok()).toBe(true)
  return assetRes.json()
}

test.describe('Offline queue hardening', () => {
  test('never stores password in queue on failed offline close and scrubs dirty queue on load', async ({ browser, request }) => {
    const { token: adminToken } = await apiLogin(request, ADMIN)
    const asset = await createTestAsset(request, adminToken, `Offline Close Asset ${Date.now()}`)

    const { token: engToken } = await apiLogin(request, ENGINEER)
    const createRes = await request.post('/api/jobs', {
      headers: { Authorization: `Bearer ${engToken}` },
      data: {
        asset_id: asset.id,
        type: 'inspection',
        din_type: 'inspection',
        title: 'Offline close test WO',
        priority: 'medium',
        loto_required: false,
      },
    })
    expect(createRes.ok(), `POST /api/jobs failed: ${createRes.status()} ${await createRes.text()}`).toBe(true)
    const job = await createRes.json()

    const { token: mgrToken } = await apiLogin(request, MANAGER)
    const mgrHeaders = { Authorization: `Bearer ${mgrToken}` }
    const engHeaders = { Authorization: `Bearer ${engToken}` }

    // Tick any default mandatory checklist steps before submitting/closing
    for (const step of job.checklists || []) {
      await request.post(`/api/jobs/${job.id}/checklists/${step.id}/toggle`, { headers: engHeaders, data: {} })
    }

    const r1 = await request.post(`/api/jobs/${job.id}/action/send`, { headers: engHeaders, data: {} })
    expect(r1.ok(), `send failed: ${r1.status()} ${await r1.text()}`).toBe(true)
    const r2 = await request.post(`/api/jobs/${job.id}/action/approve`, { headers: mgrHeaders, data: {} })
    expect(r2.ok(), `approve failed: ${r2.status()} ${await r2.text()}`).toBe(true)
    const r3 = await request.post(`/api/jobs/${job.id}/action/start`, { headers: engHeaders, data: {} })
    expect(r3.ok(), `start failed: ${r3.status()} ${await r3.text()}`).toBe(true)
    const r4 = await request.post(`/api/jobs/${job.id}/action/review`, { headers: engHeaders, data: {} })
    expect(r4.ok(), `review failed: ${r4.status()} ${await r4.text()}`).toBe(true)

    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const page = await context.newPage()
    await uiLogin(page, MANAGER)

    // Verify dirty queue entries are scrubbed/stripped on load
    await page.evaluate(() => {
      localStorage.setItem(
        'cmms_offline_queue',
        JSON.stringify([
          { id: 'dirty-login', method: 'POST', url: '/api/login', body: { email: 'x@test', password: 'leaked' } },
          { id: 'dirty-close', method: 'POST', url: '/api/jobs/1/action/close', body: { signature_password: 'leaked' } },
        ]),
      )
    })
    await page.goto(`/jobs/${job.id}`, { waitUntil: 'networkidle' })
    const scrubbedRaw = await page.evaluate(() => localStorage.getItem('cmms_offline_queue'))
    expect(scrubbedRaw).not.toContain('leaked')
    expect(JSON.parse(scrubbedRaw || '[]')).toEqual([])

    // Open Close & Complete modal, fill signature password, then go offline and submit
    await page.getByRole('button', { name: 'Close job' }).click()
    await page.getByPlaceholder('Re-enter your login password to close').fill(MANAGER.password)

    await context.setOffline(true)
    await page.getByRole('button', { name: 'Confirm Job Closure' }).click()

    await expect(
      page.locator('.toast', {
        hasText: 'This action needs your password and cannot be saved offline. Reconnect and try again.',
      }),
    ).toBeVisible({ timeout: 5000 })

    const queueAfterClose = await page.evaluate(() => localStorage.getItem('cmms_offline_queue'))
    expect(queueAfterClose || '[]').not.toContain(MANAGER.password)
    expect(queueAfterClose || '[]').not.toContain('signature_password')
    expect(JSON.parse(queueAfterClose || '[]')).toEqual([])

    await context.setOffline(false)
    await context.close()
  })

  test('logout clears queue & cache; same-user relogin keeps queue; different-user login discards without replaying', async ({ browser, request }) => {
    const { token: adminToken } = await apiLogin(request, ADMIN)
    const asset = await createTestAsset(request, adminToken, `Offline Isolation Asset ${Date.now()}`)

    const { token: engToken } = await apiLogin(request, ENGINEER)
    const { token: mgrToken } = await apiLogin(request, MANAGER)
    const engHeaders = { Authorization: `Bearer ${engToken}` }
    const mgrHeaders = { Authorization: `Bearer ${mgrToken}` }

    const jobRes = await request.post('/api/jobs', {
      headers: engHeaders,
      data: {
        asset_id: asset.id,
        type: 'inspection',
        din_type: 'inspection',
        title: 'Offline queue user isolation WO',
        priority: 'medium',
        loto_required: false,
      },
    })
    expect(jobRes.ok(), `POST /api/jobs failed: ${jobRes.status()} ${await jobRes.text()}`).toBe(true)
    const job = await jobRes.json()

    expect((await request.post(`/api/jobs/${job.id}/action/send`, { headers: engHeaders, data: {} })).ok()).toBe(true)
    expect((await request.post(`/api/jobs/${job.id}/action/approve`, { headers: mgrHeaders, data: {} })).ok()).toBe(true)
    expect((await request.post(`/api/jobs/${job.id}/action/start`, { headers: engHeaders, data: {} })).ok()).toBe(true)

    // 1. Logout clears queue and cmms_cache_*
    const ctx1 = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const page1 = await ctx1.newPage()
    await uiLogin(page1, ENGINEER)
    await page1.goto(`/jobs/${job.id}`, { waitUntil: 'networkidle' })
    await ctx1.setOffline(true)
    await page1.getByPlaceholder('Detail repairs, alignment measurements, and verification testing performed...').fill('Queued before logout')
    await page1.getByRole('button', { name: 'Save Work Details' }).click()
    await page1.waitForFunction(() => JSON.parse(localStorage.getItem('cmms_offline_queue') || '[]').length === 1)

    await ctx1.setOffline(false)
    await page1.locator('.header-logout-btn').click()
    await page1.waitForURL((u) => u.pathname.endsWith('/login'))
    const afterLogout = await page1.evaluate(() => ({
      queue: JSON.parse(localStorage.getItem('cmms_offline_queue') || '[]'),
      cacheKeys: Object.keys(localStorage).filter((k) => k.startsWith('cmms_cache_')),
    }))
    expect(afterLogout.queue).toEqual([])
    expect(afterLogout.cacheKeys).toEqual([])
    await ctx1.close()

    // 2. Same-user relogin preserves and replays queue after session expiry
    const ctx2 = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const page2 = await ctx2.newPage()
    await uiLogin(page2, ENGINEER)
    await page2.goto(`/jobs/${job.id}`, { waitUntil: 'networkidle' })
    await ctx2.setOffline(true)
    await page2.getByPlaceholder('Detail repairs, alignment measurements, and verification testing performed...').fill('Same user replay note')
    await page2.getByRole('button', { name: 'Save Work Details' }).click()
    await page2.waitForFunction(() => JSON.parse(localStorage.getItem('cmms_offline_queue') || '[]').length === 1)

    // Simulate session expiry (token removed, NOT explicit logout) BEFORE reconnecting
    await page2.evaluate(() => {
      localStorage.removeItem('cmms_token')
      localStorage.removeItem('cmms_user_id')
    })
    await ctx2.setOffline(false)
    const queueBeforeRelogin = await page2.evaluate(() => JSON.parse(localStorage.getItem('cmms_offline_queue') || '[]'))
    expect(queueBeforeRelogin.length).toBe(1)

    await uiLogin(page2, ENGINEER)

    await expect(
      page2.locator('.toast', { hasText: /Synced 1 queued offline update/i }),
    ).toBeVisible({ timeout: 10000 })
    await page2.waitForFunction(() => JSON.parse(localStorage.getItem('cmms_offline_queue') || '[]').length === 0)
    const updatedJobRes = await request.get(`/api/jobs/${job.id}`, { headers: engHeaders })
    const updatedJob = await updatedJobRes.json()
    expect(updatedJob.action_taken).toBe('Same user replay note')
    await ctx2.close()

    // 3. Different user login discards User A's items without replaying them and shows toast
    const ctx3 = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const page3 = await ctx3.newPage()
    await uiLogin(page3, ENGINEER)
    await page3.goto(`/jobs/${job.id}`, { waitUntil: 'networkidle' })
    await ctx3.setOffline(true)
    await page3.getByPlaceholder('Detail repairs, alignment measurements, and verification testing performed...').fill('Must NEVER overwrite by Manager')
    await page3.getByRole('button', { name: 'Save Work Details' }).click()
    await page3.waitForFunction(() => JSON.parse(localStorage.getItem('cmms_offline_queue') || '[]').length === 1)

    // Track any PUT /work requests sent after Manager logs in
    const replayedWorkUrls = []
    page3.on('request', (req) => {
      if (req.method() === 'PUT' && req.url().includes(`/api/jobs/${job.id}/work`)) {
        replayedWorkUrls.push(req.url())
      }
    })

    // Simulate session expiry for Engineer BEFORE reconnecting, then Manager logs in
    await page3.evaluate(() => {
      localStorage.removeItem('cmms_token')
      localStorage.removeItem('cmms_user_id')
    })
    await ctx3.setOffline(false)
    await uiLogin(page3, MANAGER)

    await expect(
      page3.locator('.toast', { hasText: 'Offline changes from a different user were discarded.' }),
    ).toBeVisible({ timeout: 10000 })

    const afterDiffUser = await page3.evaluate(() => ({
      queue: JSON.parse(localStorage.getItem('cmms_offline_queue') || '[]'),
      cacheKeys: Object.keys(localStorage).filter((k) => k.startsWith('cmms_cache_')),
    }))
    expect(afterDiffUser.queue).toEqual([])
    expect(replayedWorkUrls).toEqual([])

    const jobAfterDiffRes = await request.get(`/api/jobs/${job.id}`, { headers: mgrHeaders })
    const jobAfterDiff = await jobAfterDiffRes.json()
    expect(jobAfterDiff.action_taken).toBe('Same user replay note')
    await ctx3.close()
  })

  test('flushOfflineQueue stops, preserves all items, and shows toast on 409 ownership mismatch', async ({ browser, request }) => {
    const { token: adminToken } = await apiLogin(request, ADMIN)
    const asset = await createTestAsset(request, adminToken, `Offline 409 Asset ${Date.now()}`)
    const { token: engToken, user: engUser } = await apiLogin(request, ENGINEER)
    const { token: mgrToken } = await apiLogin(request, MANAGER)
    const engHeaders = { Authorization: `Bearer ${engToken}` }
    const mgrHeaders = { Authorization: `Bearer ${mgrToken}` }

    const job = await (await request.post('/api/jobs', {
      headers: engHeaders,
      data: { asset_id: asset.id, type: 'repair', title: '409 Ownership Stop WO', priority: 'medium', loto_required: false },
    })).json()
    await request.post(`/api/jobs/${job.id}/action/send`, { headers: engHeaders, data: {} })
    await request.post(`/api/jobs/${job.id}/action/approve`, { headers: mgrHeaders, data: {} })
    await request.post(`/api/jobs/${job.id}/action/start`, { headers: engHeaders, data: {} })

    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const page = await ctx.newPage()
    await uiLogin(page, ENGINEER)

    let requestCount = 0
    await page.route(`**/api/jobs/${job.id}/work`, async (route) => {
      requestCount++
      await route.fulfill({
        status: 409,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Queued action belongs to a different user.' }),
      })
    })

    await page.evaluate(({ jId, eId }) => {
      localStorage.setItem(
        'cmms_offline_queue',
        JSON.stringify([
          { id: 'item-409-first', method: 'PUT', url: `/api/jobs/${jId}/work`, body: { action_taken: 'First fails 409' }, user_id: eId },
          { id: 'item-409-second', method: 'PUT', url: `/api/jobs/${jId}/work`, body: { action_taken: 'Second must stay queued' }, user_id: eId },
        ]),
      )
    }, { jId: job.id, eId: engUser.id })
    await page.evaluate(() => window.dispatchEvent(new Event('cmms_queue_change')))

    await expect(
      page.locator('.toast', { hasText: 'Offline changes from a different user were discarded.' }),
    ).toBeVisible({ timeout: 10000 })

    // Only the first request ran; both the 409 item and subsequent item remain queued
    expect(requestCount).toBe(1)
    const remainingIds = await page.evaluate(() => JSON.parse(localStorage.getItem('cmms_offline_queue') || '[]').map((x) => x.id))
    expect(remainingIds).toEqual(['item-409-first', 'item-409-second'])
    await ctx.close()
  })

  test('logout during in-flight flushOfflineQueue bumps session generation and never restores cleared queue', async ({ browser, request }) => {
    const { token: adminToken } = await apiLogin(request, ADMIN)
    const asset = await createTestAsset(request, adminToken, `Offline LogoutRace Asset ${Date.now()}`)
    const { token: engToken, user: engUser } = await apiLogin(request, ENGINEER)
    const { token: mgrToken } = await apiLogin(request, MANAGER)
    const engHeaders = { Authorization: `Bearer ${engToken}` }
    const mgrHeaders = { Authorization: `Bearer ${mgrToken}` }

    const job = await (await request.post('/api/jobs', {
      headers: engHeaders,
      data: { asset_id: asset.id, type: 'repair', title: 'Logout Race WO', priority: 'medium', loto_required: false },
    })).json()
    await request.post(`/api/jobs/${job.id}/action/send`, { headers: engHeaders, data: {} })
    await request.post(`/api/jobs/${job.id}/action/approve`, { headers: mgrHeaders, data: {} })
    await request.post(`/api/jobs/${job.id}/action/start`, { headers: engHeaders, data: {} })

    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const page = await ctx.newPage()
    await uiLogin(page, ENGINEER)

    let releaseFirstRequest
    const firstRequestStarted = new Promise((resolve) => {
      releaseFirstRequest = resolve
    })
    let sentCount = 0
    await page.route(`**/api/jobs/${job.id}/work`, async (route) => {
      sentCount++
      // Hold first request in flight until user clicks Log out
      if (sentCount === 1) {
        releaseFirstRequest(route)
        return
      }
      await route.continue()
    })

    const initialGen = await page.evaluate(() => parseInt(localStorage.getItem('cmms_session_gen') || '0', 10))
    await page.evaluate(({ jId, eId }) => {
      localStorage.setItem(
        'cmms_offline_queue',
        JSON.stringify([
          { id: 'item-inflight', method: 'PUT', url: `/api/jobs/${jId}/work`, body: { action_taken: 'In flight before logout' }, user_id: eId },
          { id: 'item-after-logout', method: 'PUT', url: `/api/jobs/${jId}/work`, body: { action_taken: 'Must never restore' }, user_id: eId },
        ]),
      )
    }, { jId: job.id, eId: engUser.id })

    await page.evaluate(() => window.dispatchEvent(new Event('cmms_queue_change')))
    const heldRoute = await firstRequestStarted

    // Log out while item 1 is still in flight -> confirmation appears because flush is in flight -> confirm Log out
    await page.locator('.header-logout-btn').click()
    const logoutModal = page.locator('[role="dialog"]', { hasText: 'You have 2 unsynced changes that will be discarded if you log out. Log out anyway?' })
    await expect(logoutModal).toBeVisible({ timeout: 5000 })
    await logoutModal.getByRole('button', { name: 'Log out', exact: true }).click()
    await page.waitForURL((u) => u.pathname.endsWith('/login'))

    const genAfterLogout = await page.evaluate(() => parseInt(localStorage.getItem('cmms_session_gen') || '0', 10))
    expect(genAfterLogout).toBeGreaterThan(initialGen)

    // Complete held request after logout; flushOfflineQueue must NOT restore queue
    await heldRoute.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ id: job.id }) })
    await page.waitForTimeout(400)

    const queueAfterSettled = await page.evaluate(() => JSON.parse(localStorage.getItem('cmms_offline_queue') || '[]'))
    expect(queueAfterSettled).toEqual([])
    expect(sentCount).toBe(1)
    await ctx.close()
  })

  test('blocks offline admin edits, warns honestly on queued field actions, and confirms logout when offline', async ({ browser, request }) => {
    const { token: adminToken } = await apiLogin(request, ADMIN)
    const asset = await createTestAsset(request, adminToken, `Offline Allowlist Asset ${Date.now()}`)
    const { token: engToken } = await apiLogin(request, ENGINEER)
    const { token: mgrToken } = await apiLogin(request, MANAGER)
    const engHeaders = { Authorization: `Bearer ${engToken}` }
    const mgrHeaders = { Authorization: `Bearer ${mgrToken}` }

    const job = await (await request.post('/api/jobs', {
      headers: engHeaders,
      data: { asset_id: asset.id, type: 'repair', title: 'Offline Allowlist Field WO', priority: 'medium', loto_required: false },
    })).json()
    await request.post(`/api/jobs/${job.id}/action/send`, { headers: engHeaders, data: {} })
    await request.post(`/api/jobs/${job.id}/action/approve`, { headers: mgrHeaders, data: {} })
    await request.post(`/api/jobs/${job.id}/action/start`, { headers: engHeaders, data: {} })

    // 1. Non-allowlisted Admin user, role, and site edits are blocked offline and nothing is queued
    const ctxAdmin = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const pAdmin = await ctxAdmin.newPage()
    await uiLogin(pAdmin, ADMIN)
    await pAdmin.goto('/users', { waitUntil: 'networkidle' })

    // Admin user edit offline -> blocked
    await pAdmin.getByRole('button', { name: 'Edit user Admin', exact: true }).click()
    await ctxAdmin.setOffline(true)
    await pAdmin.getByRole('button', { name: 'Save Changes', exact: true }).click()
    await expect(
      pAdmin.locator('.toast', { hasText: "This change needs a connection and can't be saved offline. Reconnect and try again." }).last(),
    ).toBeVisible({ timeout: 5000 })
    await expect(pAdmin.locator('.toast', { hasText: 'User profile updated successfully.' })).toHaveCount(0)
    await pAdmin.locator('.modal button[aria-label="Close"]').last().click()

    // Admin role edit offline -> blocked
    await ctxAdmin.setOffline(false)
    await pAdmin.getByRole('button', { name: /^Roles \(/i }).click()
    await pAdmin.locator('tr', { hasText: 'Technician' }).getByRole('button', { name: /Edit/i }).click()
    await ctxAdmin.setOffline(true)
    await pAdmin.getByRole('button', { name: /Save/i }).click()
    await expect(
      pAdmin.locator('.toast', { hasText: "This change needs a connection and can't be saved offline. Reconnect and try again." }).last(),
    ).toBeVisible({ timeout: 5000 })
    await pAdmin.locator('.modal button[aria-label="Close"]').last().click()

    // Admin site edit offline -> blocked
    await ctxAdmin.setOffline(false)
    await pAdmin.getByRole('button', { name: /^Plants & Sites \(/i }).click()
    await pAdmin.locator('tr', { hasText: 'SITE-01' }).getByRole('button', { name: /Edit/i }).click()
    await ctxAdmin.setOffline(true)
    await pAdmin.getByRole('button', { name: /Save/i }).click()
    await expect(
      pAdmin.locator('.toast', { hasText: "This change needs a connection and can't be saved offline. Reconnect and try again." }).last(),
    ).toBeVisible({ timeout: 5000 })
    expect(await pAdmin.evaluate(() => JSON.parse(localStorage.getItem('cmms_offline_queue') || '[]'))).toEqual([])
    await ctxAdmin.close()

    // 2. Allow-listed field action shows honest warning toast, and offline logout prompts & preserves on Cancel
    const ctxField = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const pField = await ctxField.newPage()
    await uiLogin(pField, ENGINEER)
    await pField.goto(`/jobs/${job.id}`, { waitUntil: 'networkidle' })
    await ctxField.setOffline(true)

    await pField.getByPlaceholder('Detail repairs, alignment measurements, and verification testing performed...').fill('Honest offline field note')
    await pField.getByRole('button', { name: 'Save Work Details' }).click()
    await expect(
      pField.locator('.toast', { hasText: "Saved offline. It will sync when you're back online." }),
    ).toBeVisible({ timeout: 5000 })
    await expect(pField.locator('.toast', { hasText: 'Work details saved.' })).toHaveCount(0)

    // Attempt logout while offline -> asks confirmation; Cancel keeps queue
    await pField.locator('.header-logout-btn').click()
    const confirmModal = pField.locator('[role="dialog"]', {
      hasText: 'You have 1 unsynced changes that will be discarded if you log out. Log out anyway?',
    })
    await expect(confirmModal).toBeVisible({ timeout: 5000 })
    await confirmModal.getByRole('button', { name: 'Cancel', exact: true }).click()
    await expect(confirmModal).toHaveCount(0)
    expect((await pField.evaluate(() => JSON.parse(localStorage.getItem('cmms_offline_queue') || '[]'))).length).toBe(1)

    // Confirm Log out -> redirects to /login and clears queue
    await pField.locator('.header-logout-btn').click()
    await expect(confirmModal).toBeVisible({ timeout: 5000 })
    await confirmModal.getByRole('button', { name: 'Log out', exact: true }).click()
    await pField.waitForURL((u) => u.pathname.endsWith('/login'))
    expect(await pField.evaluate(() => JSON.parse(localStorage.getItem('cmms_offline_queue') || '[]'))).toEqual([])
    await ctxField.close()
  })
})
