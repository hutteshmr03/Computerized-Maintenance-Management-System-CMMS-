import { test, expect } from '@playwright/test'

const DEMO_ROLES = [
  { role: 'admin', email: 'superadmin@cmms.test', password: 'SuperAdmin@123' },
  { role: 'plant_head', email: 'planthead@cmms.test', password: 'PlantHead@123' },
  { role: 'maintenance_manager', email: 'manager@cmms.test', password: 'Manager@123' },
  { role: 'maintenance_engineer', email: 'engineer@cmms.test', password: 'Engineer@123' },
  { role: 'technician', email: 'tech@cmms.test', password: 'Tech@123' },
  { role: 'store_manager', email: 'store@cmms.test', password: 'Store@123' },
  { role: 'production_manager', email: 'production@cmms.test', password: 'Prod@123' },
  { role: 'purchase_manager', email: 'purchase@cmms.test', password: 'Purchase@123' },
  { role: 'quality_manager', email: 'quality@cmms.test', password: 'Quality@123' },
  { role: 'auditor', email: 'auditor@cmms.test', password: 'Audit@123' },
]

const MATRIX = [
  { width: 1440, height: 900, colorScheme: 'light' },
  { width: 1440, height: 900, colorScheme: 'dark' },
  { width: 1024, height: 768, colorScheme: 'light' },
  { width: 1024, height: 768, colorScheme: 'dark' },
  { width: 768, height: 1024, colorScheme: 'light' },
  { width: 768, height: 1024, colorScheme: 'dark' },
]

async function waitForPageSettled(page) {
  await page.waitForLoadState('networkidle')
  await page
    .waitForFunction(() => !document.querySelector('.loading, [aria-busy="true"]'), null, { timeout: 10000 })
    .catch(() => {})
  await page.waitForTimeout(150)
}

test.beforeAll(async ({ request }) => {
  // Warm up lazy-seeded endpoints sequentially so React StrictMode double-fetches in dev never race
  const loginRes = await request.post('/api/login', {
    data: { email: DEMO_ROLES[0].email, password: DEMO_ROLES[0].password },
  })
  if (loginRes.ok()) {
    const { token } = await loginRes.json()
    const headers = { Authorization: `Bearer ${token}` }
    await request.get('/api/sops', { headers })
    await request.get('/api/iot/dashboard', { headers })
  }
})

for (const cfg of MATRIX) {
  test(`UI smoke @ ${cfg.width}x${cfg.height} (${cfg.colorScheme}) across all 10 roles`, async ({ browser }) => {
    const context = await browser.newContext({
      viewport: { width: cfg.width, height: cfg.height },
      colorScheme: cfg.colorScheme,
    })
    const page = await context.newPage()

    const pageErrors = []
    const consoleErrors = []
    const badResponses = []
    let saw403 = false

    page.on('pageerror', (err) => {
      pageErrors.push(`pageerror: ${err?.message || String(err)}`)
    })
    page.on('console', (msg) => {
      if (msg.type() === 'error') {
        const text = msg.text()
        if (text.includes('status of 403') && saw403) return
        consoleErrors.push(`console.error: ${text}`)
      }
    })
    page.on('response', (res) => {
      const status = res.status()
      const url = res.url()
      if (status >= 400) {
        if (status === 403 && url.includes('/api/')) {
          saw403 = true
          return
        }
        badResponses.push(`${status} ${res.request().method()} ${url}`)
      }
    })

    for (const acc of DEMO_ROLES) {
      await page.goto('/login', { waitUntil: 'networkidle' })
      await page.fill('input[type="email"], input[name="email"]', acc.email)
      await page.fill('input[type="password"]', acc.password)
      await Promise.all([
        page.waitForURL((u) => !u.pathname.endsWith('/login'), { timeout: 15000 }),
        page.click('button[type="submit"]'),
      ])
      await waitForPageSettled(page)

      // Dark mode verification on Home
      if (cfg.colorScheme === 'dark') {
        const colors = await page.evaluate(() => {
          const bodyBg = getComputedStyle(document.body).backgroundColor
          const card = document.querySelector('.card, .panel')
          const cardBg = card ? getComputedStyle(card).backgroundColor : bodyBg
          return { bodyBg, cardBg }
        })
        expect(colors.bodyBg, `${acc.role} bodyBg must not be light in dark mode`).not.toBe('rgb(255, 255, 255)')
        expect(colors.cardBg, `${acc.role} cardBg must not be white in dark mode`).not.toBe('rgb(255, 255, 255)')
      }

      // Collect every sidebar route rendered for this role
      const sidebarRoutes = await page.evaluate(() => {
        const links = Array.from(document.querySelectorAll('.cmms-sidebar a.sidebar-link'))
        return links.map((a) => a.getAttribute('href')).filter(Boolean)
      })
      expect(sidebarRoutes.length, `No sidebar routes found for ${acc.role}`).toBeGreaterThan(0)

      for (const route of sidebarRoutes) {
        const link = page.locator(`.cmms-sidebar a.sidebar-link[href="${route}"]`).first()
        const box = await link.boundingBox().catch(() => null)
        if (!box || box.x < 0 || box.width <= 0) {
          const toggle = page.locator('.sidebar-toggle-btn').first()
          if (await toggle.isVisible().catch(() => false)) {
            await toggle.click()
            await page.waitForTimeout(220)
          }
        }
        const boxAfter = await link.boundingBox().catch(() => null)
        if (boxAfter && boxAfter.x >= 0 && boxAfter.width > 0) {
          await link.click()
        } else {
          await page.goto(route, { waitUntil: 'networkidle' })
        }
        await waitForPageSettled(page)

        // Check Reports MTBF tab specifically when visiting /reports
        if (route === '/reports') {
          const mtbfTab = page.getByRole('tab', { name: /mtbf/i }).first()
          if (await mtbfTab.count()) {
            await mtbfTab.click()
            await waitForPageSettled(page)
          }
        }

        // Check Breakdowns modal fixed-grid responsiveness when visiting /breakdowns
        if (route === '/breakdowns') {
          const openBtn = page.locator('table button').first()
          if (await openBtn.count()) {
            await openBtn.click()
            await waitForPageSettled(page)
            const modalOverflow = await page.evaluate(
              () => document.documentElement.scrollWidth - window.innerWidth,
            )
            expect(
              modalOverflow,
              `Horizontal overflow in Breakdowns modal (${acc.role} @ ${cfg.width}x${cfg.height})`,
            ).toBeLessThanOrEqual(0)
            const closeBtn = page.locator('.modal button, .modal-box button').filter({ hasText: /✕|close|cancel/i }).first()
            if (await closeBtn.count()) {
              await closeBtn.click()
              await page.waitForTimeout(100)
            }
          }
        }

        const overflow = await page.evaluate(
          () => document.documentElement.scrollWidth - window.innerWidth,
        )
        expect(
          overflow,
          `Horizontal overflow on ${route} for ${acc.role} @ ${cfg.width}x${cfg.height} (${cfg.colorScheme})`,
        ).toBeLessThanOrEqual(0)
      }

      // Clean logout before next role
      const outBtn = page.locator('.header-logout-btn')
      if (await outBtn.isVisible().catch(() => false)) {
        await outBtn.click()
        await page.waitForURL((u) => u.pathname.endsWith('/login'), { timeout: 10000 })
      } else {
        await page.evaluate(() => {
          localStorage.removeItem('cmms_token')
        })
      }
    }

    // Verify :focus-visible outline behavior on /login
    await page.goto('/login', { waitUntil: 'networkidle' })
    const toggleBtn = page.locator('.login-toggle-btn')
    await toggleBtn.click()
    const mouseMatches = await toggleBtn.evaluate((el) => el.matches(':focus-visible'))
    expect(mouseMatches, 'Mouse click on button must not trigger :focus-visible').toBe(false)

    await page.keyboard.press('Tab')
    const focused = await page.evaluate(() => {
      const el = document.activeElement
      if (!el) return null
      const st = getComputedStyle(el)
      return {
        tag: el.tagName,
        matchesFocusVisible: el.matches(':focus-visible'),
        outlineStyle: st.outlineStyle,
        outlineWidth: parseFloat(st.outlineWidth || '0'),
      }
    })
    expect(focused?.matchesFocusVisible).toBe(true)
    expect(focused?.outlineStyle).not.toBe('none')
    expect(focused?.outlineWidth).toBeGreaterThan(0)

    await context.close()

    expect(pageErrors, `Uncaught exceptions: ${pageErrors.join(' | ')}`).toEqual([])
    expect(consoleErrors, `Console errors: ${consoleErrors.join(' | ')}`).toEqual([])
    expect(badResponses, `Failed HTTP responses: ${badResponses.join(' | ')}`).toEqual([])
  })
}
