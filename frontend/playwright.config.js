import fs from 'node:fs'
import path from 'node:path'
import { defineConfig } from '@playwright/test'

function resolveExecutablePath() {
  if (process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH) {
    return process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH
  }
  const localApp = process.env.LOCALAPPDATA || ''
  if (!localApp) return undefined
  const candidates = [
    path.join(localApp, 'ms-playwright', 'chromium_headless_shell-1248', 'chrome-headless-shell-win64', 'chrome-headless-shell.exe'),
    path.join(localApp, 'ms-playwright', 'chromium-1248', 'chrome-win64', 'chrome.exe'),
  ]
  for (const p of candidates) {
    if (fs.existsSync(p)) return p
  }
  return undefined
}

const exe = resolveExecutablePath()

export default defineConfig({
  testDir: './e2e',
  timeout: 180_000,
  fullyParallel: false,
  workers: 1,
  reporter: [['list']],
  use: {
    baseURL: process.env.PLAYWRIGHT_BASE_URL || 'http://127.0.0.1:5173',
    headless: true,
    ...(exe ? { launchOptions: { executablePath: exe } } : {}),
  },
})
