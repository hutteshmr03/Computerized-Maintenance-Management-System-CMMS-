import { test, expect } from '@playwright/test'

const ADMIN = { email: 'superadmin@cmms.test', password: 'SuperAdmin@123' }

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

test.describe('Medium priority UI integrity checks (Issues 9, 10, 12, 13)', () => {
  test('Issue 12: Reports KPI cards and CSV preserve genuine zero and null values without demo fallbacks', async ({ page, request }) => {
    const auth = await apiLogin(request, ADMIN.email, ADMIN.password)
    await seedBrowserSession(page, auth)

    await page.route('**/api/reports/kpis**', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          year: 2026,
          pm_compliance_pct: 0,
          pm_on_time: 0,
          pm_total: 2,
          backlog_hours: 0,
          open_orders_count: 0,
          wrench_time_pct: 0,
          mtbf_hours: null,
          mttr_hours: 0,
          mtta_hours: 0,
          total_cost: 0,
          failure_count: 0,
          availability: null,
          planned_pct: 0,
          pm_compliance: 0,
          maintenance_hours: 0,
        }),
      })
    })

    await page.goto('/reports')
    await expect(page.locator('.page-reports h1')).toBeVisible()

    const figures = await page.locator('.page-reports .figure').allInnerTexts()
    const joined = figures.join('\n')
    expect(joined).not.toContain('18.5 h')
    expect(joined).not.toContain('68%')
    expect(joined).not.toContain('68.0%')
    expect(joined).not.toContain('0.8 h')
    expect(joined).not.toContain('142 h')
    expect(joined).toContain('0%')
    expect(joined).toContain('0 h')
    expect(joined).toContain('n/a')

    // Verify client-side KPI CSV export preserves 0 and omits fake fallbacks
    const [download] = await Promise.all([
      page.waitForEvent('download'),
      page.getByRole('button', { name: /Export CSV/i }).click(),
    ])
    const stream = await download.createReadStream()
    const chunks = []
    for await (const chunk of stream) chunks.push(chunk)
    const csvText = Buffer.concat(chunks).toString('utf8')
    expect(csvText).toContain('"0","0"')
    expect(csvText).not.toContain('18.5')
    expect(csvText).not.toContain('68.0')
    expect(csvText).not.toContain('0.8')

    // Valid decimals render properly
    await page.unroute('**/api/reports/kpis**')
    await page.route('**/api/reports/kpis**', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          year: 2026,
          pm_compliance_pct: 83.4,
          backlog_hours: 12.6,
          wrench_time_pct: 47.2,
          mtbf_hours: 310.5,
          mttr_hours: 3.2,
          mtta_hours: 1.4,
          availability: 98.7,
          planned_pct: 83.4,
          maintenance_hours: 24.5,
        }),
      })
    })
    await page.getByRole('button', { name: /Refresh Data/i }).click()
    await expect(page.locator('.page-reports')).toContainText('12.6 h')
    await expect(page.locator('.page-reports')).toContainText('47.2%')
    await expect(page.locator('.page-reports')).toContainText('1.4 h')
    await expect(page.locator('.page-reports')).toContainText('24.5 h')
  })

  test('Issue 13: Gantt day alignment and unchanged save roundtrip across Asia/Kolkata, UTC, and DST (America/New_York)', async ({ browser, request }, testInfo) => {
    const baseURL = testInfo.project.use.baseURL || process.env.PLAYWRIGHT_BASE_URL || 'http://127.0.0.1:5173'
    const auth = await apiLogin(request, ADMIN.email, ADMIN.password)
    const scenarios = [
      {
        label: 'Asia/Kolkata 5:30 PM same-day 9 AM & 11 PM + outside/overlap clipping',
        timezoneId: 'Asia/Kolkata',
        // Dec 28, 2026 17:30 IST == Dec 28 12:00:00Z
        fixedNowIso: '2026-12-28T12:00:00.000Z',
        jobs: [
          {
            id: 901, wo_number: 'WO-AM', title: 'Morning Job', asset: 'Pump AM', criticality: 'B', priority: 'medium',
            assigned_to_name: 'Suresh', estimated_hours: 2,
            // Dec 28 09:00 IST == Dec 28 03:30Z
            start: '2026-12-28T03:30:00Z', end: '2026-12-28T05:30:00Z',
          },
          {
            id: 902, wo_number: 'WO-PM', title: 'Evening Job', asset: 'Pump PM', criticality: 'B', priority: 'medium',
            assigned_to_name: 'Suresh', estimated_hours: 1,
            // Dec 28 22:30 IST == Dec 28 17:00Z
            start: '2026-12-28T17:00:00Z', end: '2026-12-28T18:00:00Z',
          },
          {
            id: 903, wo_number: 'WO-YEST', title: 'Yesterday Job', asset: 'Pump Y', criticality: 'B', priority: 'medium',
            assigned_to_name: 'Suresh', estimated_hours: 2,
            start: '2026-12-27T04:00:00Z', end: '2026-12-27T06:00:00Z',
          },
          {
            id: 904, wo_number: 'WO-OUT-OLD', title: 'Outside Past', asset: 'Old M', criticality: 'B', priority: 'low',
            assigned_to_name: 'Suresh', estimated_hours: 2,
            start: '2026-12-20T04:00:00Z', end: '2026-12-20T06:00:00Z',
          },
          {
            id: 905, wo_number: 'WO-OUT-FUT', title: 'Outside Future', asset: 'Fut M', criticality: 'B', priority: 'low',
            assigned_to_name: 'Suresh', estimated_hours: 2,
            start: '2027-01-15T04:00:00Z', end: '2027-01-15T06:00:00Z',
          },
          {
            id: 906, wo_number: 'WO-CLIP', title: 'Year-end Clipped', asset: 'Clip M', criticality: 'A', priority: 'high',
            assigned_to_name: 'Suresh', estimated_hours: 72,
            // Starts Dec 25 (before Dec 26 window start), ends Dec 28 -> clipped to cols 2 / span 3
            start: '2026-12-25T04:00:00Z', end: '2026-12-28T06:00:00Z',
          },
        ],
        expectedOffsets: {
          'WO-AM': '4 / span 1', // Day index 2 (26=0,27=1,28=2) -> gridColumn 2+2 = 4
          'WO-PM': '4 / span 1',
          'WO-YEST': '3 / span 1',
          'WO-CLIP': '2 / span 3',
        },
        excluded: ['WO-OUT-OLD', 'WO-OUT-FUT'],
        roundtripWo: 'WO-AM',
        expectedLocalInput: '2026-12-28T09:00',
        shiftedLocalInput: '2026-12-28T10:00',
        expectedSavedIso: '2026-12-28T03:30:00.000Z',
        expectedShiftedStartIso: '2026-12-28T04:30:00.000Z',
        expectedOriginalEndIso: '2026-12-28T05:30:00Z',
      },
      {
        label: 'UTC month-end + year-end midnight boundary',
        timezoneId: 'UTC',
        fixedNowIso: '2026-12-30T23:00:00.000Z', // Window Dec 28..Jan 10
        jobs: [
          {
            id: 911, wo_number: 'WO-DEC31', title: 'Dec 31 24h', asset: 'Gen Z', criticality: 'B', priority: 'medium',
            assigned_to_name: 'Suresh', estimated_hours: 24,
            start: '2026-12-31T00:00:00Z', end: '2027-01-01T00:00:00Z',
          },
          {
            id: 912, wo_number: 'WO-JAN1', title: 'Jan 1 Job', asset: 'Gen J', criticality: 'B', priority: 'medium',
            assigned_to_name: 'Suresh', estimated_hours: 2,
            start: '2027-01-01T09:00:00Z', end: '2027-01-01T11:00:00Z',
          },
        ],
        expectedOffsets: {
          'WO-DEC31': '5 / span 1', // Dec 28=0,29=1,30=2,31=3 -> col 5, stays 1 day!
          'WO-JAN1': '6 / span 1',  // Jan 1=4 -> col 6
        },
        excluded: [],
        roundtripWo: 'WO-JAN1',
        expectedLocalInput: '2027-01-01T09:00',
        shiftedLocalInput: '2027-01-01T10:00',
        expectedSavedIso: '2027-01-01T09:00:00.000Z',
        expectedShiftedStartIso: '2027-01-01T10:00:00.000Z',
        expectedOriginalEndIso: '2027-01-01T11:00:00Z',
      },
      {
        label: 'America/New_York DST spring-forward day positioning',
        timezoneId: 'America/New_York',
        // Mar 8, 2026 is US DST spring forward; current time Mar 8 18:00 EDT == 22:00Z (window Mar 6..19)
        fixedNowIso: '2026-03-08T22:00:00.000Z',
        jobs: [
          {
            id: 921, wo_number: 'WO-DST', title: 'DST Afternoon', asset: 'Chiller NY', criticality: 'B', priority: 'medium',
            assigned_to_name: 'Suresh', estimated_hours: 2,
            // Mar 9 08:00 EDT == Mar 9 12:00Z
            start: '2026-03-09T12:00:00Z', end: '2026-03-09T14:00:00Z',
          },
        ],
        expectedOffsets: {
          'WO-DST': '5 / span 1', // Mar 6=0, Mar 7=1, Mar 8=2, Mar 9=3 -> col 5
        },
        excluded: [],
        roundtripWo: 'WO-DST',
        expectedLocalInput: '2026-03-09T08:00',
        shiftedLocalInput: '2026-03-09T09:00',
        expectedSavedIso: '2026-03-09T12:00:00.000Z',
        expectedShiftedStartIso: '2026-03-09T13:00:00.000Z',
        expectedOriginalEndIso: '2026-03-09T14:00:00Z',
      },
    ]

    for (const sc of scenarios) {
      const ctx = await browser.newContext({ timezoneId: sc.timezoneId, baseURL })
      const page = await ctx.newPage()
      await page.clock.install({ time: new Date(sc.fixedNowIso) })
      await seedBrowserSession(page, auth)

      let mockJobs = sc.jobs.map((j) => ({ ...j }))
      const reschedulePayloads = []
      await page.route('**/api/jobs/gantt', async (route) => {
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(mockJobs) })
      })
      await page.route('**/api/jobs/*/reschedule', async (route) => {
        const urlParts = route.request().url().split('/')
        const jobId = Number(urlParts[urlParts.length - 2])
        const body = JSON.parse(route.request().postData() || '{}')
        reschedulePayloads.push(body)
        mockJobs = mockJobs.map((j) => {
          if (j.id !== jobId) return j
          const origDurMs = new Date(j.end).getTime() - new Date(j.start).getTime()
          const nextStart = body.scheduled_start || j.start
          const nextEnd = body.scheduled_start
            ? new Date(new Date(nextStart).getTime() + origDurMs).toISOString()
            : j.end
          return { ...j, start: nextStart, end: nextEnd }
        })
        const updated = mockJobs.find((j) => j.id === jobId)
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            id: jobId,
            status: 'created',
            scheduled_start: updated.start,
            scheduled_end: updated.end,
          }),
        })
      })

      await page.goto('/gantt')
      await expect(page.locator('h1')).toContainText('Gantt')

      for (const hiddenWo of sc.excluded) {
        await expect(page.getByText(hiddenWo)).toHaveCount(0)
      }

      for (const [woNum, expectedCol] of Object.entries(sc.expectedOffsets)) {
        const link = page.locator('a', { hasText: woNum })
        await expect(link).toBeVisible()
        const barWrap = link.locator('xpath=../../following-sibling::div[1]')
        const gridCol = await barWrap.evaluate((el) => el.style.gridColumn)
        expect(gridCol, `${sc.label} ${woNum}`).toBe(expectedCol)
      }

      // 1) Unchanged save omits scheduled_start & estimated_hours and preserves original timestamps
      const rtLink = page.locator('a', { hasText: sc.roundtripWo })
      await rtLink.locator('xpath=../../following-sibling::div[1]/div').click()
      const startInput = page.locator('.modal input[type="datetime-local"]')
      await expect(startInput).toBeVisible()
      await expect(startInput).toHaveValue(sc.expectedLocalInput)
      await page.getByRole('button', { name: 'Save Schedule' }).click()
      await expect.poll(() => reschedulePayloads.length).toBe(1)
      expect(reschedulePayloads[0], `${sc.label} unchanged payload omits untouched fields`).toEqual({})

      const rtJobAfterUnchanged = mockJobs.find((j) => j.wo_number === sc.roundtripWo)
      expect(new Date(rtJobAfterUnchanged.start).toISOString()).toBe(sc.expectedSavedIso)
      expect(new Date(rtJobAfterUnchanged.end).toISOString()).toBe(new Date(sc.expectedOriginalEndIso).toISOString())

      // 2) Changing ONLY start sends scheduled_start, omits estimated_hours, and preserves original duration
      await rtLink.locator('xpath=../../following-sibling::div[1]/div').click()
      await expect(startInput).toBeVisible()
      await startInput.fill(sc.shiftedLocalInput)
      await page.getByRole('button', { name: 'Save Schedule' }).click()
      await expect.poll(() => reschedulePayloads.length).toBe(2)
      expect(reschedulePayloads[1].scheduled_start, `${sc.label} shifted start`).toBe(sc.expectedShiftedStartIso)
      expect(reschedulePayloads[1].estimated_hours, `${sc.label} unchanged duration omitted`).toBeUndefined()

      const rtJobAfterShift = mockJobs.find((j) => j.wo_number === sc.roundtripWo)
      const expectedOrigDurMs = new Date(sc.expectedOriginalEndIso).getTime() - new Date(sc.expectedSavedIso).getTime()
      expect(
        new Date(rtJobAfterShift.end).getTime() - new Date(rtJobAfterShift.start).getTime(),
        `${sc.label} preserved duration`,
      ).toBe(expectedOrigDurMs)

      await ctx.close()
    }
  })

  test('Issue 9 & 10 UI: Calibration form rejects invalid dates and Transfers preserves historical source', async ({ page, request }) => {
    const auth = await apiLogin(request, ADMIN.email, ADMIN.password)
    await seedBrowserSession(page, auth)

    // Issue 9: Calibration date validation in UI modal
    await page.goto('/calibration')
    await page.getByRole('button', { name: '+ Log Calibration' }).click()
    await page.locator('#cal-last').fill('2026-06-10')
    await page.locator('#cal-next').fill('2026-06-05')
    await page.locator('#cal-by').fill('Metrology')
    await page.locator('#cal-cert').fill('CERT-UI-1')
    await page.getByRole('button', { name: 'Save Calibration' }).click()
    await expect(page.locator('.modal')).toContainText('Next due date must be later than the last calibrated date.')

    // Issue 10: Paginated Transfers table shows immutable snapshots, Unknown fallback, auth checks, and full pages
    const allTransfers = [
      {
        id: 501,
        asset: { id: 1, code: 'AST-1', name: 'Forklift Hist', from: 'Bay Alpha' },
        from_location: 'Bay Alpha',
        to: 'Bay Beta',
        status: 'approved',
        reason: 'Completed historical move',
        requested_by: 'Engineer',
        requested_by_id: 4,
        created_at: '2026-12-01T10:00:00',
      },
      {
        id: 502,
        asset: { id: 1, code: 'AST-1', name: 'Legacy Row', from: 'Unknown' },
        from_location: 'Unknown',
        to: 'Bay Gamma',
        status: 'rejected',
        reason: 'Legacy row',
        requested_by: 'Engineer',
        requested_by_id: 4,
        created_at: '2026-11-01T10:00:00',
      },
      {
        id: 503,
        asset: { id: 1, code: 'AST-1', name: 'Self Requested Move', from: 'Bay Alpha' },
        from_location: 'Bay Alpha',
        to: 'Bay Beta',
        status: 'pending',
        reason: 'Self approval must be blocked',
        requested_by: auth.user.name,
        requested_by_id: auth.user.id,
        created_at: '2026-12-02T10:00:00',
      },
      {
        id: 504,
        asset: { id: 1, code: 'AST-1', name: 'Peer Pending Move', from: 'Bay Beta' },
        from_location: 'Bay Beta',
        to: 'Bay Delta',
        status: 'pending',
        reason: 'Peer approval allowed',
        requested_by: 'Engineer',
        requested_by_id: 4,
        created_at: '2026-12-03T10:00:00',
      },
    ]
    for (let i = 0; i < 100; i++) {
      allTransfers.push({
        id: 600 + i,
        asset: { id: 1, code: `AST-P-${i}`, name: `Filler Pump ${i}`, from: 'Bay Beta' },
        from_location: 'Bay Beta',
        to: 'Bay Delta',
        status: 'approved',
        reason: 'Filler transfer row',
        requested_by: 'Engineer',
        requested_by_id: 4,
        created_at: '2026-10-01T08:00:00',
      })
    }
    // Page 2 historical record with a destination name snapshot preserved even if location was later renamed
    allTransfers.push({
      id: 701,
      asset: { id: 1, code: 'AST-HIST-2', name: 'Page 2 Historical Lathe', from: 'Historical Depot Old' },
      from_location: 'Historical Depot Old',
      to: 'Renamed Snapshot Bay',
      status: 'approved',
      reason: 'Historical page 2 snapshot',
      requested_by: 'Engineer',
      requested_by_id: 4,
      created_at: '2026-09-01T08:00:00',
    })

    const requestedQueries = []
    await page.route('**/api/locations', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          { id: 1, name: 'Current Renamed Facility Bay', site_id: 1, site_name: 'Main Plant' },
        ]),
      })
    })
    await page.route('**/api/transfers*', async (route) => {
      const url = new URL(route.request().url())
      const limit = Math.max(1, Number(url.searchParams.get('limit') || '100'))
      const offset = Math.max(0, Number(url.searchParams.get('offset') || '0'))
      requestedQueries.push({ limit, offset })
      const pageItems = allTransfers.slice(offset, offset + limit)
      await route.fulfill({
        status: 200,
        headers: {
          'content-type': 'application/json',
          'x-total-count': String(allTransfers.length),
          'access-control-expose-headers': 'X-Total-Count',
        },
        body: JSON.stringify(pageItems),
      })
    })

    await page.goto('/transfers')
    await expect.poll(() => requestedQueries.length).toBeGreaterThanOrEqual(1)
    expect(requestedQueries[0]).toEqual({ limit: 100, offset: 0 })

    await expect(page.locator('table')).toContainText('Bay Alpha to Bay Beta')
    await expect(page.locator('table')).toContainText('Unknown to Bay Gamma')
    await expect(page.getByText(`Showing 1–100 of ${allTransfers.length} transfers`)).toBeVisible()

    // Separation of duties in Transfers UI: self-requested row hides Approve/Reject; peer row shows them
    const selfRow = page.locator('tbody tr', { hasText: 'Self Requested Move' })
    await expect(selfRow.getByRole('button', { name: 'Approve' })).toHaveCount(0)
    await expect(selfRow.getByRole('button', { name: 'Reject' })).toHaveCount(0)

    const peerRow = page.locator('tbody tr', { hasText: 'Peer Pending Move' })
    await expect(peerRow.getByRole('button', { name: 'Approve' })).toBeVisible()
    await expect(peerRow.getByRole('button', { name: 'Reject' })).toBeVisible()

    // Page 2 loads historical records and preserves historical destination name snapshot
    await page.getByRole('button', { name: /Next/i }).click()
    await expect.poll(() => requestedQueries.some((q) => q.offset === 100)).toBeTruthy()
    await expect(page.getByText(`Showing 101–${allTransfers.length} of ${allTransfers.length} transfers`)).toBeVisible()
    await expect(page.locator('table')).toContainText('Historical Depot Old to Renamed Snapshot Bay')
  })
})
