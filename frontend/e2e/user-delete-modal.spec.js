import { test, expect } from '@playwright/test'

const ADMIN = { email: 'superadmin@cmms.test', password: 'SuperAdmin@123' }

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

test('Users page uses styled delete modals (no browser confirm) and supports permanent delete & recreation', async ({ browser, request }) => {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const page = await ctx.newPage()

  let nativeDialogSeen = false
  page.on('dialog', async (d) => {
    nativeDialogSeen = true
    await d.dismiss()
  })

  await uiLogin(page, ADMIN)
  await page.goto('/users', { waitUntil: 'networkidle' })

  const tag = Date.now().toString().slice(-6)
  const username = `e2edel_${tag}`
  const fullName = `E2E User ${tag}`
  const email = `e2edel_${tag}@cmms.test`

  // 1. Create user via UI modal
  await page.getByRole('button', { name: '+ Create User' }).click()
  await page.locator('#usr-username').fill(username)
  await page.locator('#usr-fullname').fill(fullName)
  await page.locator('#usr-email').fill(email)
  await page.locator('#usr-role').selectOption('quality_manager')
  await page.locator('#usr-password').fill('E2eUserPass@123')
  await page.getByRole('button', { name: 'Create User', exact: true }).click()
  await expect(page.locator('.toast', { hasText: 'User account created successfully.' })).toBeVisible({ timeout: 10000 })

  const row = page.locator('tr', { hasText: email })
  await expect(row).toBeVisible()

  // 2. Delete user via styled modal (permanent option)
  await row.getByRole('button', { name: `Delete user ${fullName}` }).click()
  const delModal = page.locator('.modal, [role="dialog"]').last()
  await expect(delModal.locator('#delete-user-modal-title')).toHaveText('Delete User Account')
  await delModal.locator('#delete-user-permanent').check()
  await delModal.getByRole('button', { name: 'Delete Permanently', exact: true }).click()
  await expect(page.locator('.toast', { hasText: `User '${fullName}' permanently deleted.` })).toBeVisible({ timeout: 10000 })
  await expect(page.locator('tr', { hasText: email })).toHaveCount(0)

  // 3. Re-create same user & verify recreate after permanent delete succeeds cleanly
  await page.getByRole('button', { name: '+ Create User', exact: true }).click()
  await page.locator('#usr-username').fill(username)
  await page.locator('#usr-fullname').fill(fullName)
  await page.locator('#usr-email').fill(email)
  await page.locator('#usr-role').selectOption('quality_manager')
  await page.locator('#usr-password').fill('E2eUserPass@123')
  await page.getByRole('button', { name: 'Create User', exact: true }).click()
  await expect(page.locator('.toast', { hasText: 'User account created successfully.' })).toBeVisible({ timeout: 10000 })
  await expect(page.locator('tr', { hasText: email })).toBeVisible()
  await page.locator('tr', { hasText: email }).getByRole('button', { name: `Delete user ${fullName}` }).click()
  await page.locator('.modal, [role="dialog"]').last().getByRole('button', { name: 'Delete / Archive User', exact: true }).click()
  await expect(page.locator('tr', { hasText: email })).toHaveCount(0)

  // 3. Create custom role and verify styled Delete Role modal
  const tokenRes = await request.post('/api/login', { data: ADMIN })
  const { token } = await tokenRes.json()
  const roleSlug = `e2e_role_${tag}`
  const roleName = `E2E Role ${tag}`
  const createRoleRes = await request.post('/api/roles', {
    headers: { Authorization: `Bearer ${token}` },
    data: { name: roleSlug, display_name: roleName, privileges: ['asset.view'] },
  })
  expect(createRoleRes.ok()).toBe(true)

  await page.reload({ waitUntil: 'networkidle' })
  await page.getByRole('button', { name: /^Roles \(/i }).click()
  const roleRow = page.locator('tr', { hasText: roleSlug })
  await expect(roleRow).toBeVisible()
  await roleRow.getByRole('button', { name: /Delete/i }).click()
  const roleDelModal = page.locator('.modal, [role="dialog"]').last()
  await expect(roleDelModal.locator('#delete-role-modal-title')).toHaveText('Delete Custom Role')
  await roleDelModal.getByRole('button', { name: 'Delete Role' }).click()
  await expect(page.locator('.toast', { hasText: `Role "${roleName}" deleted.` })).toBeVisible({ timeout: 10000 })
  await expect(page.locator('tr', { hasText: roleSlug })).toHaveCount(0)

  // 4. Verify SOP contributor protection surfaces 409 inside DeleteUserModal + Deactivate Instead works
  const sopEmail = `e2esop_${tag}@cmms.test`
  const sopUserName = `E2E SOP Author ${tag}`
  const sopCreateRes = await request.post('/api/admin/users', {
    headers: { Authorization: `Bearer ${token}` },
    data: { username: `e2esop_${tag}`, full_name: sopUserName, name: sopUserName, email: sopEmail, role: 'maintenance_engineer', password: 'E2eUserPass@123' },
  })
  expect(sopCreateRes.ok()).toBe(true)
  const loginSop = await (await request.post('/api/login', { data: { email: sopEmail, password: 'E2eUserPass@123' } })).json()
  await request.post('/api/auth/reset-password', {
    headers: { Authorization: `Bearer ${loginSop.token}` },
    data: { current_password: 'E2eUserPass@123', new_password: 'E2eUserPass@456' },
  })
  const loginSop2 = await (await request.post('/api/login', { data: { email: sopEmail, password: 'E2eUserPass@456' } })).json()
  await request.post('/api/sops', {
    headers: { Authorization: `Bearer ${loginSop2.token}` },
    data: { sop_code: `SOP-E2E-${tag}`, title: 'E2E Protected SOP', version: '1.0', procedure_steps: ['S1'] },
  })

  await page.getByRole('button', { name: /^Users \(/i }).click()
  await page.reload({ waitUntil: 'networkidle' })
  const sopRow = page.locator('tr', { hasText: sopEmail })
  await expect(sopRow).toBeVisible()
  await sopRow.getByRole('button', { name: `Delete user ${sopUserName}` }).click()
  const sopDelModal = page.locator('.modal, [role="dialog"]').last()
  await sopDelModal.locator('#delete-user-permanent').check()
  await sopDelModal.getByRole('button', { name: 'Delete Permanently', exact: true }).click()
  await expect(sopDelModal.locator('[role="alert"]')).toContainText(/sop/i)
  await sopDelModal.getByRole('button', { name: 'Deactivate Instead', exact: true }).click()
  await expect(sopRow).toContainText('Inactive')

  expect(nativeDialogSeen).toBe(false)
  await ctx.close()
})

test('Dropdown getAll loads > 25,000 records cleanly without silent truncation', async ({ browser }) => {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const page = await ctx.newPage()
  await uiLogin(page, ADMIN)

  let maxOffsetSeen = 0
  await page.route('**/api/assets?**', async (route) => {
    const u = new URL(route.request().url())
    const offset = Number(u.searchParams.get('offset') || '0')
    const limit = Number(u.searchParams.get('limit') || '1000')
    if (offset > maxOffsetSeen) maxOffsetSeen = offset
    const total = 26000
    const end = Math.min(total, offset + limit)
    const items = []
    for (let i = offset; i < end; i++) {
      items.push({ id: i + 1, code: `AST-${String(i + 1).padStart(5, '0')}`, name: `Machine ${i + 1}`, criticality: 'B', location: 'Plant A' })
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      headers: { 'X-Total-Count': String(total), 'X-Result-Truncated': 'false' },
      body: JSON.stringify(items),
    })
  })
  await page.goto('/jobs/new', { waitUntil: 'networkidle' })
  const optCount = await page.locator('select').first().locator('option').count()
  expect(maxOffsetSeen).toBe(25000)
  expect(optCount).toBe(26001)
  await expect(page.locator('select').first().locator('option[value="26000"]')).toContainText('AST-26000')
  await ctx.close()
})
