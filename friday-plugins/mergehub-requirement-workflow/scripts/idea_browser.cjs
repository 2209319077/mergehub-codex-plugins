// Local, ephemeral browser. No authentication, project code, arbitrary JS test hooks or live APIs.
const fs = require('node:fs')
const path = require('node:path')

async function launch() {
  const { chromium } = require('playwright')
  const options = { headless: true, chromiumSandbox: true }
  try {
    return await chromium.launch(options)
  } catch {
    return chromium.launch({ ...options, channel: 'chrome' })
  }
}

async function perform(frame, { action, selector, value }) {
  const item = frame.locator('css=' + selector)
  switch (action) {
    case 'click': return item.click()
    case 'hover': return item.hover()
    case 'press': return item.press(value)
    case 'fill': return item.fill(value)
    case 'select': return item.selectOption(value)
    case 'visible': return item.waitFor({ state: 'visible' })
    case 'hidden': return item.waitFor({ state: 'hidden' })
    case 'text':
      await item.waitFor({ state: 'visible' })
      return item.filter({ hasText: value }).waitFor({ state: 'visible' })
    case 'value':
      if (await item.inputValue() !== value) throw Error('value')
      return
    default: throw Error('unsupported action')
  }
}

async function run(browser, input) {
  const context = await browser.newContext({
    viewport: { width: 1366, height: 820 }, offline: true, serviceWorkers: 'block',
    locale: 'zh-CN', acceptDownloads: false,
  })
  let problem
  await context.route('**/*', route => {
    problem = '原型尝试加载外部资源'
    return route.abort()
  })
  const page = await context.newPage()
  page.setDefaultTimeout(4000)
  page.on('pageerror', () => { problem = '原型脚本异常' })
  page.on('console', e => { if (e.type() === 'error') problem = '控制台报错或 CSP 拦截' })
  page.on('dialog', d => { problem = '原型使用浏览器原生弹窗'; d.dismiss().catch(() => {}) })
  const ensureClean = () => { if (problem) throw Error(problem) }
  async function reset() {
    await page.setContent('<!doctype html><style>body{margin:0}iframe{display:block;width:100%;height:100vh;border:0}</style>')
    await page.evaluate(src => new Promise(resolve => {
      const frame = document.createElement('iframe')
      frame.sandbox = 'allow-scripts'
      frame.addEventListener('load', () => resolve(), { once: true })
      frame.srcdoc = src
      document.body.appendChild(frame)
    }), input.html)
    ensureClean()
    return page.frameLocator('iframe')
  }
  async function capture(file) {
    await page.screenshot({ path: path.join(input.directory, file), type: 'jpeg', quality: 78, animations: 'disabled' })
    ensureClean()
  }
  for (const [i, test] of input.cases.entries()) {
    const frame = await reset()
    for (const [j, step] of test.steps.entries()) {
      try {
        await perform(frame, step)
        ensureClean()
      } catch {
        throw Error(`第 ${i + 1} 个场景第 ${j + 1} 步未通过（${problem || step.action}）`)
      }
    }
    await capture(`case-${i + 1}.jpg`)
  }
  await reset()
  await capture('cover.jpg')
}

async function main() {
  const input = JSON.parse(fs.readFileSync(0, 'utf8'))
  let browser
  try {
    browser = await launch()
    await run(browser, input)
    console.log(JSON.stringify({ ok: true, browser: 'Chromium ' + browser.version() }))
  } catch (error) {
    // Do not echo Playwright's logs, HTML, form data or environment details.
    const message = browser ? error.message.split('\n')[0].slice(0, 110) : '请检查 Playwright 与本机 Chrome 或 Chromium'
    console.log(JSON.stringify({ ok: false, message }))
  } finally {
    if (browser) await browser.close()
  }
}
main().catch(() => { process.exitCode = 1 })
