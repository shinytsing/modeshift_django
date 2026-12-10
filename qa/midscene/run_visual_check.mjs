/**
 * Midscene 语义级视觉异常检查执行器。
 *
 * ## 它和 Playwright 确定性探针的分工
 *
 * `qa/ui/visual_integrity.py` 用 DOM 几何 + 像素统计判断白屏、横向溢出、
 * 元素重叠、坐标不齐、破图 —— 确定、离线、可重复。
 * 本脚本用 Midscene 的 PlaywrightAgent 让视觉模型「看一眼截图」，判断
 * 整体观感、遮挡、报错文案、渲染成功态这类语义问题。
 *
 * ## 当前环境的重要事实
 *
 * 2026-12-10 实测：Gemini 返回 400 "User location is not supported"、
 * DeepSeek 返回 402 Insufficient Balance、本地 Ollama 只有纯文本 qwen2.5:7b、
 * 平台内置 VLM 返回 401。也就是说**没有可用 VLM**。
 * 因此本脚本在缺少 MIDSCENE_MODEL_* 配置时必须输出 status=skipped，
 * 绝不伪造通过，也不把 skipped 算成失败去卡 CI。
 *
 * ## 用法
 *
 *     node run_visual_check.mjs                       # 自动检测 VLM，缺则 skipped
 *     QA_SESSIONID=<sessionid> node run_visual_check.mjs
 *     MIDSCENE_MODEL_BASE_URL=... MIDSCENE_MODEL_API_KEY=... \
 *       MIDSCENE_MODEL_NAME=... MIDSCENE_MODEL_FAMILY=... node run_visual_check.mjs
 *
 * 结果：results/visual-anomaly.json（HTML 报告 --visual-report 消费）
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import yaml from 'js-yaml';
import { chromium } from 'playwright';
import { PlaywrightAgent } from '@midscene/web/playwright';

const here = path.dirname(fileURLToPath(import.meta.url));
const caseFile = path.resolve(here, 'visual-anomaly-cases.yaml');
const outFile = path.resolve(here, 'results/visual-anomaly.json');
const shotDir = path.resolve(here, 'results/visual-shots');
const baseUrl = (process.env.BASE_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');

const REQUIRED_ENV = [
  'MIDSCENE_MODEL_BASE_URL',
  'MIDSCENE_MODEL_API_KEY',
  'MIDSCENE_MODEL_NAME',
  'MIDSCENE_MODEL_FAMILY',
];

function argOf(flag, fallback) {
  const i = process.argv.indexOf(flag);
  return i >= 0 && process.argv[i + 1] ? process.argv[i + 1] : fallback;
}

const cfg = yaml.load(fs.readFileSync(caseFile, 'utf8'));
const checks = Array.isArray(cfg.checks) ? cfg.checks : [];
const targetPath = cfg.target || '/tools/food_randomizer/';

const result = {
  engine: 'midscene-ai-vision',
  generated_at: new Date().toISOString(),
  status: 'skipped',
  base_url: baseUrl,
  target: targetPath,
  model: {
    name: process.env.MIDSCENE_MODEL_NAME || null,
    family: process.env.MIDSCENE_MODEL_FAMILY || null,
    base_url: process.env.MIDSCENE_MODEL_BASE_URL || null,
    api_key: process.env.MIDSCENE_MODEL_API_KEY ? '已配置（不写入报告）' : null,
  },
  skip_reason: null,
  checks: [],
  notes: [
    'Midscene 的 aiAssert 是视觉语言模型的语义判断，存在非确定性；',
    '精确坐标对齐、像素级布局、白屏判定由确定性几何探针负责，不在此层。',
    'status=skipped 表示未验证，不代表通过，也不代表失败。',
  ],
};

/** 缺配置 / 明确要求时，只登记 checks 为 skipped，不启动浏览器也不调模型。 */
function emitSkipped(reason) {
  result.status = 'skipped';
  result.skip_reason = reason;
  result.checks = checks.map((c) => ({
    id: c.id,
    title: c.title,
    type: c.type || 'assert',
    severity: c.severity || 'warning',
    prompt: c.prompt,
    note: c.note || null,
    status: 'skipped',
    reason: reason,
    duration_ms: 0,
    screenshot: null,
  }));
  write();
  console.log(`[midscene-visual] SKIPPED: ${reason}`);
  console.log(`[midscene-visual] ${checks.length} 条语义检查登记为「未验证」→ ${path.relative(here, outFile)}`);
}

function write() {
  fs.mkdirSync(path.dirname(outFile), { recursive: true });
  fs.writeFileSync(outFile, JSON.stringify(result, null, 2), 'utf8');
}

const missing = REQUIRED_ENV.filter((k) => !process.env[k]);
if (argOf('--skip', '') === 'true' || missing.length) {
  emitSkipped(
    missing.length
      ? `缺少 VLM 配置：${missing.join(', ')}。2026-12-10 实测可用通道：Gemini 400 地域限制、DeepSeek 402 余额不足、本地 Ollama 仅纯文本模型。`
      : '命令行指定 --skip true',
  );
  process.exit(0);
}

// ---- 有 VLM：真实执行 ---------------------------------------------------
fs.mkdirSync(shotDir, { recursive: true });
const sessionId = process.env.QA_SESSIONID || '';
const browser = await chromium.launch({
  channel: process.env.QA_BROWSER_CHANNEL || 'chrome',
  headless: process.env.MIDSCENE_HEADED !== 'true',
});
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
if (sessionId) {
  await context.addCookies([{ name: 'sessionid', value: sessionId, url: baseUrl + '/' }]);
}
const page = await context.newPage();
const consoleErrors = [];
page.on('console', (m) => { if (m.type === 'error') consoleErrors.push(m.text.slice(0, 200)); });
page.on('pageerror', (e) => consoleErrors.push(String(e).slice(0, 200)));
page.on('dialog', async (d) => { await d.accept().catch(() => {}); });

let agent;
try {
  await page.goto(baseUrl + targetPath, { waitUntil: 'domcontentloaded', timeout: 60000 });
  await page.waitForTimeout(2000); // 等前端渲染与异步数据，语义断言前先让画面稳定
  agent = new PlaywrightAgent(page);

  for (const [i, c] of checks.entries()) {
    const started = Date.now();
    const rec = {
      id: c.id,
      title: c.title,
      type: c.type || 'assert',
      severity: c.severity || 'warning',
      prompt: c.prompt,
      note: c.note || null,
      status: 'passed',
      reason: null,
      duration_ms: 0,
      screenshot: null,
    };
    process.stdout.write(`  [${i + 1}/${checks.length}] ${c.id} ${c.title} ... `);
    try {
      if (rec.type === 'query') {
        const data = await agent.aiQuery(c.prompt);
        rec.reason = JSON.stringify(data).slice(0, 600);
      } else {
        await agent.aiAssert(c.prompt);
        rec.reason = '视觉模型判定：断言成立';
      }
    } catch (err) {
      rec.status = 'failed';
      rec.reason = String(err.message || err).split('\n').slice(0, 3).join(' ').slice(0, 500);
      try {
        const shot = path.join(shotDir, `${c.id}.jpg`);
        await page.screenshot({ path: shot, type: 'jpeg', quality: 70 });
        rec.screenshot = path.relative(path.join(here, 'results'), shot);
      } catch { /* 截图失败不影响结果记录 */ }
    }
    rec.duration_ms = Date.now() - started;
    result.checks.push(rec);
    console.log(`${rec.status} ${rec.duration_ms}ms`);
  }

  result.status = result.checks.some((c) => c.status === 'failed') ? 'failed' : 'passed';
  result.notes.push(`浏览器控制台 error ${consoleErrors.length} 条`, ...consoleErrors.slice(0, 5));
} catch (err) {
  result.status = 'error';
  result.skip_reason = String(err.message || err).slice(0, 400);
  result.checks = checks.map((c) => ({
    id: c.id, title: c.title, type: c.type || 'assert', severity: c.severity || 'warning',
    prompt: c.prompt, note: c.note || null, status: 'error',
    reason: result.skip_reason, duration_ms: 0, screenshot: null,
  }));
  console.error('[midscene-visual] 执行异常：', result.skip_reason);
} finally {
  if (agent) await agent.destroy().catch(() => {});
  await context.close().catch(() => {});
  await browser.close().catch(() => {});
  write();
  console.log(`[midscene-visual] status=${result.status} → ${path.relative(here, outFile)}`);
}
