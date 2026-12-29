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

  expect(nativeDialogSeen).toBe(false)
  await ctx.close()
})
