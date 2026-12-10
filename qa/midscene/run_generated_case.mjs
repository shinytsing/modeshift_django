import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import yaml from 'js-yaml';
import { chromium } from 'playwright';
import { PlaywrightAgent } from '@midscene/web/playwright';

const here = path.dirname(fileURLToPath(import.meta.url));
const caseFile = process.env.AI_CASE_FILE || path.resolve(here, '../generated/cases/lunch-recommendation.yaml');
const baseUrl = (process.env.BASE_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');
const email = process.env.QA_MIDSCENE_EMAIL || 'qa-midscene@example.invalid';
const password = process.env.QA_MIDSCENE_PASSWORD || 'QaLocal2026!';
const cases = yaml.load(fs.readFileSync(caseFile, 'utf8'));
const testCase = cases.find((item) => item.id === 'LUNCH-UI-001');
if (!testCase) throw new Error(`LUNCH-UI-001 is missing from ${caseFile}`);

const browser = await chromium.launch({
  channel: process.env.QA_BROWSER_CHANNEL || 'chrome',
  headless: process.env.MIDSCENE_HEADED !== 'true',
});
const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
let dialogMessage = '';
page.on('dialog', async (dialog) => {
  dialogMessage = dialog.message();
  await dialog.accept();
});

try {
  await page.goto(`${baseUrl}/accounts/login/?next=/tools/food_randomizer/`);
  await page.getByRole('textbox', { name: '电子邮件:' }).fill(email);
  await page.getByRole('textbox', { name: '密码:' }).fill(password);
  await page.getByRole('button', { name: '登录' }).click();
  await page.waitForSelector('#startButton', { state: 'visible', timeout: 30000 });
  await new Promise((resolve) => setTimeout(resolve, 5000));

  const agent = new PlaywrightAgent(page);
  try {
    await agent.aiAssert('页面显示“中午吃什么”，并且可以看到选择餐种、今日心情、菜系偏好、价格区间和饮食禁忌');
    const actions = testCase.steps.map((step) => `${step.action}：${step.target}`).join('；');
    await agent.aiAct(`按测试用例执行这些步骤，不要增加其他操作：${actions}`);
    await new Promise((resolve) => setTimeout(resolve, 1500));
  } finally {
    await agent.destroy();
  }

  const resultVisible = await page.locator('#resultContainer').isVisible().catch(() => false);
  const foodName = await page.locator('#foodName').innerText().catch(() => '');
  const result = {
    case_id: testCase.id,
    result_visible: resultVisible,
    food_name: foodName,
    dialog_message: dialogMessage,
    passed: resultVisible && Boolean(foodName.trim()) && !dialogMessage,
  };
  console.log(JSON.stringify(result, null, 2));
  if (!result.passed) process.exitCode = 1;
} finally {
  await browser.close();
}
