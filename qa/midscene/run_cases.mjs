/**
 * 通用 Midscene 执行器：读 YAML 用例 → 逐条用视觉 Agent 执行 → 输出结果 JSON。
 *
 * ## 跟原来那个脚本的区别
 *
 * 原来是「一条用例写死一个 .mjs」，换成别的页面就得再写一个脚本。
 * 现在按 YAML 驱动：同一份执行器能跑任意多条用例，用例增删只改 YAML。
 *
 * ## 为什么每条用例单独开一个浏览器上下文
 *
 * 用例之间不能互相污染 Cookie、localStorage、登录态。
 * 共用一个 page 时，前一条用例点了什么、打开了什么弹窗，会渗到后一条，
 * 表现就是「单跑能过、连跑就挂」——这种假失败比没有测试更糟。
 *
 * ## 结果里为什么带 screenshot 路径
 *
 * AI 执行是黑盒，光看 `passed: false` 没法定位是页面坏了还是模型没理解。
 * 所以每条用例失败时留一张截图，人一眼能看出问题在哪。
 *
 * 用法：
 *     node run_cases.mjs                       # 跑全部 ui 用例
 *     node run_cases.mjs --only UI-001,UI-003  # 只跑指定用例
 *     node run_cases.mjs --case-file ../generated/cases/generated-ui.yaml
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import yaml from 'js-yaml';
import { chromium } from 'playwright';
import { PlaywrightAgent } from '@midscene/web/playwright';

const here = path.dirname(fileURLToPath(import.meta.url));

// --- 参数 ---------------------------------------------------------------
function argOf(flag, fallback) {
  const i = process.argv.indexOf(flag);
  return i >= 0 && process.argv[i + 1] ? process.argv[i + 1] : fallback;
}

const caseFile = path.resolve(
  here,
  argOf('--case-file', process.env.AI_CASE_FILE || '../generated/cases/generated-ui.yaml'),
);
const baseUrl = (process.env.BASE_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');
const outFile = path.resolve(here, argOf('--out', 'results/midscene-results.json'));
const shotDir = path.resolve(here, argOf('--shots', 'results/shots'));
const only = (argOf('--only', '') || '').split(',').map((s) => s.trim()).filter(Boolean);
const maxCases = Number(argOf('--limit', '0')) || 0;

const email = process.env.QA_MIDSCENE_EMAIL || 'qa-midscene@example.invalid';
const password = process.env.QA_MIDSCENE_PASSWORD || 'QaLocal2026!';

// --- 读用例 -------------------------------------------------------------
let allCases;
try {
  allCases = yaml.load(fs.readFileSync(caseFile, 'utf8'));
} catch (err) {
  console.error(`用例文件读取失败：${caseFile}\n${err.message}`);
  process.exit(2);
}
if (!Array.isArray(allCases)) {
  console.error(`用例文件顶层必须是数组：${caseFile}`);
  process.exit(2);
}

let cases = allCases.filter((c) => c.type === 'ui');
if (only.length) cases = cases.filter((c) => only.includes(c.id));
if (maxCases) cases = cases.slice(0, maxCases);

if (!cases.length) {
  console.error('没有可执行的 ui 用例');
  process.exit(2);
}

// --- 单个用例的执行 -------------------------------------------------------
async function runOne(browser, testCase) {
  const startedAt = Date.now();
  const record = {
    id: testCase.id,
    title: testCase.title,
    page: testCase.page,
    priority: testCase.priority,
    needs_auth: Boolean(testCase.needs_auth),
    passed: false,
    duration_ms: 0,
    failed_assertion: null,
    error: null,
    screenshot: null,
  };

  // 每条用例独立上下文，杜绝用例间状态串味
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  const page = await context.newPage();

  // 页面自己弹 alert 时不要卡住执行，记录下来供断言参考
  const dialogs = [];
  page.on('dialog', async (d) => {
    dialogs.push(d.message());
    await d.accept().catch(() => {});
  });

  let agent;
  try {
    if (testCase.needs_auth) {
      await login(page);
    }

    const url = `${baseUrl}/${String(testCase.page || '').replace(/^\//, '')}`;
    await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 30000 });
    await page.waitForTimeout(2500); // 给前端渲染和异步数据留时间

    agent = new PlaywrightAgent(page);

    if (testCase.steps?.length) {
      const actions = testCase.steps.join('；');
      await agent.aiAct(`严格按顺序执行这些操作，不要做额外操作：${actions}`);
    }

    // 逐条断言，第一条失败就停下，把失败原因记清楚
    for (const assertion of testCase.assertions || []) {
      try {
        await agent.aiAssert(assertion);
      } catch (err) {
        record.failed_assertion = assertion;
        record.error = String(err.message || err).split('\n')[0].slice(0, 300);
        throw err;
      }
    }

    record.passed = true;
  } catch (err) {
    if (!record.error) {
      record.error = String(err.message || err).split('\n')[0].slice(0, 300);
    }
    // 失败必留截图：光看日志分不清是页面坏了还是模型理解错了
    try {
      fs.mkdirSync(shotDir, { recursive: true });
      const shotPath = path.join(shotDir, `${testCase.id}-fail.jpg`);
      await page.screenshot({ path: shotPath, type: 'jpeg', quality: 70, fullPage: false });
      record.screenshot = path.relative(path.join(here, 'results'), shotPath);
    } catch {
      record.screenshot = null;
    }
  } finally {
    record.dialogs = dialogs;
    record.duration_ms = Date.now() - startedAt;
    if (agent) await agent.destroy().catch(() => {});
    await context.close().catch(() => {});
  }

  return record;
}

// 登录只在实际需要时做，走真实表单，避免「绕过 UI 直接塞 cookie」导致测的不是真实路径
async function login(page) {
  await page.goto(`${baseUrl}/accounts/login/`, { waitUntil: 'domcontentloaded', timeout: 30000 });
  await page.getByRole('textbox', { name: /电子邮件|Email/i }).fill(email);
  await page.getByRole('textbox', { name: /密码|Password/i }).fill(password);
  await page.getByRole('button', { name: /登录|Sign In/i }).click();
  await page.waitForLoadState('domcontentloaded');
  await page.waitForTimeout(1500);
}

// --- 主流程 -------------------------------------------------------------
const browser = await chromium.launch({
  channel: process.env.QA_BROWSER_CHANNEL || 'chrome',
  headless: process.env.MIDSCENE_HEADED !== 'true',
});

const results = [];
for (const [i, testCase] of cases.entries()) {
  process.stdout.write(`  [${i + 1}/${cases.length}] ${testCase.id} ${testCase.title} ... `);
  const r = await runOne(browser, testCase);
  results.push(r);
  console.log(r.passed ? `PASS ${r.duration_ms}ms` : `FAIL（${r.failed_assertion || r.error}）`);
}

await browser.close();

fs.mkdirSync(path.dirname(outFile), { recursive: true });
const summary = {
  generated_at: new Date().toISOString(),
  base_url: baseUrl,
  case_file: path.relative(here, caseFile),
  total: results.length,
  passed: results.filter((r) => r.passed).length,
  failed: results.filter((r) => !r.passed).length,
  results,
};
fs.writeFileSync(outFile, JSON.stringify(summary, null, 2), 'utf8');

console.log(`\n结果：${summary.passed}/${summary.total} 通过 → ${path.relative(here, outFile)}`);
if (summary.failed > 0) process.exitCode = 1;
