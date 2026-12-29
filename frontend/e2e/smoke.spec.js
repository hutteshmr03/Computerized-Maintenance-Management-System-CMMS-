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

async function assertBreakdownsTableFits(page, contextLabel) {
  const metrics = await page.evaluate(() => {
    const table = document.querySelector('.page-breakdowns .bd-table')
    if (!table) return null
    let scroller = table.parentElement
    while (scroller && scroller !== document.body) {
      const ov = getComputedStyle(scroller).overflowX
      if (ov === 'auto' || ov === 'scroll' || scroller.classList.contains('table-wrap') || scroller.classList.contains('card')) {
        break
      }
      scroller = scroller.parentElement
    }
    const btns = Array.from(table.querySelectorAll('.bd-row-action-btn'))
    const lastBtn = btns[btns.length - 1]
    const scrollerRect = scroller ? scroller.getBoundingClientRect() : null
    const btnRect = lastBtn ? lastBtn.getBoundingClientRect() : null
    const actTh = table.querySelector('th:last-child')
    const actThRect = actTh ? actTh.getBoundingClientRect() : null
    let statusOverlap = false
    for (const badge of table.querySelectorAll('.bd-status-cell .b, .bd-status-cell .badge')) {
      const rowBtn = badge.closest('tr')?.querySelector('.bd-row-action-btn')
      if (rowBtn && badge.getBoundingClientRect().right > rowBtn.getBoundingClientRect().left + 1) {
        statusOverlap = true
      }
    }
    return {
      scrollWidth: scroller ? scroller.scrollWidth : 0,
      clientWidth: scroller ? scroller.clientWidth : 0,
      btnRight: btnRect ? btnRect.right : 0,
      cardRight: scrollerRect ? scrollerRect.right : 0,
      actionsColWidth: actThRect ? actThRect.width : 0,
      statusOverlap,
    }
  })
  if (!metrics) return
  expect(
    metrics.scrollWidth,
    `Table card horizontal scroll on /breakdowns (${contextLabel}): scrollWidth=${metrics.scrollWidth} > clientWidth=${metrics.clientWidth}`,
  ).toBeLessThanOrEqual(metrics.clientWidth)
  expect(
    metrics.btnRight,
    `Last Actions button extends outside card on /breakdowns (${contextLabel})`,
  ).toBeLessThanOrEqual(metrics.cardRight + 0.5)
  expect(
    metrics.actionsColWidth,
    `Actions column too narrow on /breakdowns (${contextLabel})`,
  ).toBeGreaterThanOrEqual(112)
  expect(
    metrics.statusOverlap,
    `Status badge overlaps Actions button on /breakdowns (${contextLabel})`,
  ).toBe(false)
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
    await request.get('/api/vendors', { headers })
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

        // Check Reports MTBF & Breakdown Analysis tabs when visiting /reports
        if (route === '/reports') {
          const mtbfTab = page.getByRole('tab', { name: /mtbf/i }).first()
          if (await mtbfTab.count()) {
            await mtbfTab.click()
            await waitForPageSettled(page)
          }
          const bdAnalysisTab = page.getByRole('tab', { name: /breakdown analysis/i }).first()
          if (await bdAnalysisTab.count()) {
            await bdAnalysisTab.click()
            await waitForPageSettled(page)
          }
        }

        // Check Breakdowns modal fixed-grid responsiveness and table card fit when visiting /breakdowns
        if (route === '/breakdowns') {
          const bdTab = page.getByRole('tab', { name: /breakdown/i }).first()
          if (await bdTab.count()) {
            await bdTab.click()
            await waitForPageSettled(page)
          }
          if (cfg.width >= 1024) {
            await assertBreakdownsTableFits(page, `${acc.role} @ ${cfg.width}x${cfg.height} (${cfg.colorScheme})`)
          }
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

for (const colorScheme of ['light', 'dark']) {
  test(`Breakdowns table fits card without horizontal overflow at 1536/1366/1280/1180/1024 (${colorScheme})`, async ({ browser }) => {
    const context = await browser.newContext({
      viewport: { width: 1536, height: 900 },
      colorScheme,
    })
    const page = await context.newPage()
    await page.goto('/login', { waitUntil: 'networkidle' })
    await page.fill('input[type="email"], input[name="email"]', DEMO_ROLES[0].email)
    await page.fill('input[type="password"]', DEMO_ROLES[0].password)
    await Promise.all([
      page.waitForURL((u) => !u.pathname.endsWith('/login'), { timeout: 15000 }),
      page.click('button[type="submit"]'),
    ])
    await waitForPageSettled(page)

    for (const width of [1536, 1366, 1280, 1180, 1024]) {
      await page.setViewportSize({ width, height: 850 })
      await page.goto('/breakdowns?tab=breakdowns', { waitUntil: 'networkidle' })
      await waitForPageSettled(page)
      await assertBreakdownsTableFits(page, `${width}px (${colorScheme})`)
      const docOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
      expect(docOverflow, `Document overflow on /breakdowns @ ${width}px (${colorScheme})`).toBeLessThanOrEqual(0)
    }

    await context.close()
  })
}
