import { test, expect } from '@playwright/test'

const ADMIN = { email: 'superadmin@cmms.test', password: 'SuperAdmin@123' }
const THREE_PLANTS = [
  'Plant A - Heavy Machinery & Power',
  'Plant B - Precision Assembly & Packaging',
  'Central Logistics Hub',
]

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

async function openEditAdmin(page) {
  const editBtn = page.getByRole('button', { name: 'Edit user Admin', exact: true })
  await expect(editBtn).toBeVisible({ timeout: 10000 })
  await editBtn.click()
  const modal = page.locator('.modal, [role="dialog"]').last()
  await expect(modal).toBeVisible()
  return modal
}

test('Admin plant assignments persist across Save, Logout, Re-login, and offline queue guard', async ({ browser, request }) => {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const page = await ctx.newPage()

  try {
    await uiLogin(page, ADMIN)
    await page.goto('/users', { waitUntil: 'networkidle' })

    // 1. Admin starts with all 3 built-in plants selected
    let modal = await openEditAdmin(page)
    await expect(modal).toContainText('Plant A - Heavy Machinery & Power')
    await expect(modal).toContainText('Plant B - Precision Assembly & Packaging')
    await expect(modal).toContainText('Central Logistics Hub')

    // 2. Deliberately unselect Central Logistics Hub & Plant B -> save 1 plant -> logout & relogin -> stays 1 plant
    const multiBox = modal.locator('label', { hasText: 'Assigned Plants / Locations (Select Multiple)' }).locator('..')
    await multiBox.locator('> div').first().click()
    await multiBox.locator('label', { hasText: 'Plant B - Precision Assembly & Packaging' }).locator('input[type="checkbox"]').uncheck()
    await multiBox.locator('label', { hasText: 'Central Logistics Hub' }).locator('input[type="checkbox"]').uncheck()
    await modal.getByRole('button', { name: 'Save Changes', exact: true }).click()
    await expect(page.locator('.toast', { hasText: 'User profile updated successfully.' })).toBeVisible({ timeout: 10000 })

    // Logout via header button, log back in, reload /users
    await page.getByRole('button', { name: 'Log out' }).click()
    await page.waitForURL((u) => u.pathname.endsWith('/login'), { timeout: 10000 })
    await uiLogin(page, ADMIN)
    await page.goto('/users', { waitUntil: 'networkidle' })

    const rowAfterOne = page.locator('tr', { hasText: ADMIN.email })
    await expect(rowAfterOne).toContainText('Plant A - Heavy Machinery & Power')
    await expect(rowAfterOne).not.toContainText('Central Logistics Hub')

    // 3. Re-select all 3 plants -> Save -> Logout -> Login -> verify all 3 remain
    modal = await openEditAdmin(page)
    const multiBox2 = modal.locator('label', { hasText: 'Assigned Plants / Locations (Select Multiple)' }).locator('..')
    await multiBox2.locator('> div').first().click()
    for (const plantName of THREE_PLANTS) {
      const cb = multiBox2.locator('label', { hasText: plantName }).locator('input[type="checkbox"]')
      if (!(await cb.isChecked())) {
        await cb.check()
      }
    }
    await modal.getByRole('button', { name: 'Save Changes', exact: true }).click()
    await expect(page.locator('.toast', { hasText: 'User profile updated successfully.' })).toBeVisible({ timeout: 10000 })

    await page.getByRole('button', { name: 'Log out' }).click()
    await page.waitForURL((u) => u.pathname.endsWith('/login'), { timeout: 10000 })
    await uiLogin(page, ADMIN)
    await page.goto('/users', { waitUntil: 'networkidle' })

    modal = await openEditAdmin(page)
    for (const plantName of THREE_PLANTS) {
      await expect(modal).toContainText(plantName)
    }

    // 4. Offline save must NOT display 'User profile updated successfully.' toast
    const multiBox3 = modal.locator('label', { hasText: 'Assigned Plants / Locations (Select Multiple)' }).locator('..')
    await multiBox3.locator('> div').first().click()
    await multiBox3.locator('label', { hasText: 'Central Logistics Hub' }).locator('input[type="checkbox"]').uncheck()
    await ctx.setOffline(true)
    await modal.getByRole('button', { name: 'Save Changes', exact: true }).click()
    await expect(modal.locator('[role="alert"]')).toContainText(/offline/i, { timeout: 5000 })
    await expect(page.locator('.toast', { hasText: 'User profile updated successfully.' })).toHaveCount(0)

    // Clear queued offline test mutation cleanly before restoring online
    await page.evaluate(() => localStorage.setItem('cmms_offline_queue', '[]'))
    await ctx.setOffline(false)
    await modal.getByRole('button', { name: 'Close' }).click()
  } finally {
    // Ensure Admin retains all 3 plants in test server DB
    const loginRes = await request.post('/api/login', { data: ADMIN })
    if (loginRes.ok()) {
      const { token, user } = await loginRes.json()
      await request.put(`/api/admin/users/${user.id}`, {
        headers: { Authorization: `Bearer ${token}` },
        data: { locations: THREE_PLANTS },
      })
    }
    await ctx.close()
  }
})
