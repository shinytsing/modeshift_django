/**
 * load_vlm.mjs — Midscene 视觉模型统一加载器（多 provider / 自动探测 / 降级）
 *
 * 目标：把「有没有可用 VLM」从人工配环境变量，变成每次运行前自动判定。
 *  1. 读项目根 .env（不覆盖已有环境变量）
 *  2. 读 vlm-providers.json 注册表，按 priority 依次做最小视觉请求探测
 *  3. 选第一个真实 HTTP 200 的通道，注入 MIDSCENE_MODEL_* 四个变量
 *  4. 国内直连通道显式清空代理；海外通道挂 MIDSCENE_PROXY
 *  5. 全部不可用时返回 ok=false，调用方据此输出 skipped，不伪造通过
 *
 * 安全：key 只从 .env / 环境变量读取，探测日志与结果文件永不写入 key。
 *
 * 用法（必须在 import @midscene/web 之前调用）：
 *   const vlm = await loadVlm();
 *   if (!vlm.ok) { 输出 skipped，不伪造通过 }
 */
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CFG = JSON.parse(fs.readFileSync(path.join(HERE, '..', 'assets', 'vlm-providers.json'), 'utf8'));

const MODEL_KEYS = [
  'MIDSCENE_MODEL_BASE_URL',
  'MIDSCENE_MODEL_API_KEY',
  'MIDSCENE_MODEL_NAME',
  'MIDSCENE_MODEL_FAMILY',
];
const PROXY_KEYS = [
  'MIDSCENE_MODEL_HTTP_PROXY', 'MIDSCENE_OPENAI_HTTP_PROXY',
  'MIDSCENE_MODEL_SOCKS_PROXY', 'MIDSCENE_OPENAI_SOCKS_PROXY',
  'HTTPS_PROXY', 'HTTP_PROXY', 'https_proxy', 'http_proxy',
  'ALL_PROXY', 'all_proxy',
];

export function findProjectRoot() {
  let dir = process.cwd();
  for (let i = 0; i < 10; i += 1) {
    if (fs.existsSync(path.join(dir, 'manage.py'))) return dir;
    const up = path.dirname(dir);
    if (up === dir) break;
    dir = up;
  }
  return path.resolve(HERE, '../../../..');
}

/** 轻量 .env 解析，返回 {k:v}，不打印任何值。 */
export function readDotEnv(root) {
  const file = path.join(root, '.env');
  const out = {};
  if (!fs.existsSync(file)) return out;
  for (const raw of fs.readFileSync(file, 'utf8').split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith('#') || !line.includes('=')) continue;
    const i = line.indexOf('=');
    const k = line.slice(0, i).trim();
    let v = line.slice(i + 1).trim();
    if ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'"))) {
      v = v.slice(1, -1);
    }
    out[k] = v;
  }
  return out;
}

// ---- 最小 PNG（纯 Node 标准库，避免引入图像依赖）--------------------------
function crc32(buf) {
  let crc = 0xffffffff;
  for (const byte of buf) {
    let c = (crc ^ byte) & 0xff;
    for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    crc = c ^ (crc >>> 8);
  }
  return (crc ^ 0xffffffff) >>> 0;
}
function pngChunk(tag, data) {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length);
  const body = Buffer.concat([Buffer.from(tag, 'ascii'), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(body));
  return Buffer.concat([len, body, crc]);
}
function tinyPngBase64() {
  const w = 64, h = 64;
  const raw = Buffer.alloc((w * 3 + 1) * h);
  let p = 0;
  for (let y = 0; y < h; y += 1) {
    raw[p++] = 0; // filter: none
    for (let x = 0; x < w; x += 1) {
      const red = x >= 12 && x < 52 && y >= 12 && y < 52;
      raw[p++] = red ? 220 : 248;
      raw[p++] = red ? 40 : 248;
      raw[p++] = red ? 40 : 248;
    }
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(w, 0);
  ihdr.writeUInt32BE(h, 4);
  ihdr[8] = 8;  // bit depth
  ihdr[9] = 2;  // color type RGB
  const png = Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    pngChunk('IHDR', ihdr),
    pngChunk('IDAT', zlib.deflateSync(raw)),
    pngChunk('IEND', Buffer.alloc(0)),
  ]);
  return png.toString('base64');
}
const PROBE_IMAGE = 'data:image/png;base64,' + tinyPngBase64();

// ---- 网络 -----------------------------------------------------------------
function keyOf(provider, env) {
  if (provider.key) return provider.key;             // 本地 Ollama 等无需 key
  const fromEnv = env[provider.key_env] || '';
  return fromEnv.trim();
}

function applyNetwork(provider) {
  for (const k of PROXY_KEYS) delete process.env[k];
  process.env.NO_PROXY = '127.0.0.1,localhost,::1';
  process.env.no_proxy = '127.0.0.1,localhost,::1';
  if (provider.network === 'proxy') {
    const proxy = process.env.MIDSCENE_PROXY || 'http://127.0.0.1:7890';
    process.env.MIDSCENE_MODEL_HTTP_PROXY = proxy;
    for (const k of ['HTTPS_PROXY', 'HTTP_PROXY', 'https_proxy', 'http_proxy']) {
      process.env[k] = proxy;
    }
  }
}

/** 发一个最小视觉请求；绝不把 key 写进日志或结果。 */
async function probeOne(provider, key, timeoutMs) {
  const url = provider.base_url.replace(/\/$/, '') + '/chat/completions';
  const body = {
    model: provider.model,
    messages: [{ role: 'user', content: [
      { type: 'image_url', image_url: { url: PROBE_IMAGE } },
      { type: 'text', text: 'What is the dominant color in this image? Answer with one word.' },
    ] }],
    max_tokens: 32,
  };
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  const started = Date.now();
  try {
    const res = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: 'Bearer ' + key,
      },
      body: JSON.stringify(body),
      signal: ctrl.signal,
    });
    const text = await res.text();
    if (res.status !== 200) {
      return { ok: false, http: res.status, latency_ms: Date.now() - started,
               reason: text.replace(/"(?:api_key|key)"\s*:\s*"[^"]*"/gi, '"key":"***"').slice(0, 220) };
    }
    let content = '';
    try {
      const doc = JSON.parse(text);
      const c = doc.choices?.[0]?.message?.content;
      content = typeof c === 'string' ? c : (Array.isArray(c) ? c.map((x) => x.text || '').join(' ') : '');
    } catch { /* 非 JSON 但 200，仍算连通 */ }
    if (!content.trim() && !text.includes('choices')) {
      return { ok: false, http: 200, latency_ms: Date.now() - started, reason: '响应无内容' };
    }
    return { ok: true, http: 200, latency_ms: Date.now() - started,
             answer: content.trim().slice(0, 60) };
  } catch (err) {
    return { ok: false, http: 0, latency_ms: Date.now() - started,
             reason: String(err && err.message || err).slice(0, 200) };
  } finally {
    clearTimeout(timer);
  }
}

function readCache(root) {
  const f = path.join(root, CFG.probe.cache_file);
  try {
    const doc = JSON.parse(fs.readFileSync(f, 'utf8'));
    if (Date.now() - doc.at_ms < CFG.probe.cache_ttl_sec * 1000) return doc;
  } catch { /* 无缓存或过期 */ }
  return null;
}
function writeCache(root, providerId) {
  const f = path.join(root, CFG.probe.cache_file);
  fs.mkdirSync(path.dirname(f), { recursive: true });
  fs.writeFileSync(f, JSON.stringify({ at_ms: Date.now(), provider: providerId }, null, 2));
}

/**
 * 探测并注入配置。
 * @param {{probe?: boolean, provider?: string, force?: boolean,
 *          exclude?: string[]}} opts
 * @returns {Promise<{ok:boolean, provider:string|null, model:string|null,
 *                    attempts:Array, reason:string|null}>}
 */
export async function loadVlm(opts = {}) {
  const root = findProjectRoot();
  const env = readDotEnv(root);
  // .env 只补齐未设置的变量，命令行显式 export 优先
  for (const [k, v] of Object.entries(env)) {
    if (v !== '' && process.env[k] === undefined) process.env[k] = v;
  }

  const attempts = [];
  const forceId = opts.provider || process.env.VLM_PROVIDER || '';
  const wantProbe = opts.probe !== false;
  const excluded = new Set(opts.exclude || []);
  const forced = forceId ? CFG.providers.find((p) => p.id === forceId) : null;

  let candidates = CFG.providers
    .filter((p) => p.enabled && !excluded.has(p.id))
    .sort((a, b) => a.priority - b.priority);
  if (forceId) {
    if (!forced) {
      return { ok: false, provider: null, model: null, attempts,
               reason: `VLM_PROVIDER=${forceId} 不在注册表中` };
    }
    candidates = [forced];
  }

  // 缓存命中：跳过重复探测，直接复用上次真实通过的通道
  const cache = !opts.force && !forceId && !excluded.size ? readCache(root) : null;
  if (cache && wantProbe) {
    const hit = candidates.find((p) => p.id === cache.provider);
    if (hit && keyOf(hit, process.env)) {
      applyProvider(hit, keyOf(hit, process.env));
      attempts.push({ id: hit.id, label: hit.label, free: hit.free,
                      result: 'passed', reason: '命中探测缓存（TTL 内）', http: 200 });
      return { ok: true, provider: hit.id, model: hit.model, attempts, reason: null };
    }
  }

  for (const p of candidates) {
    const model = p.model_env ? (process.env[p.model_env] || p.model_default) : p.model;
    const pp = { ...p, model };
    const key = keyOf(pp, process.env);
    if (!key) {
      attempts.push({ id: p.id, label: p.label, free: p.free, result: 'skipped',
                      reason: `未配置 ${p.key_env || 'key'}${p.signup ? '，申请地址：' + p.signup : ''}` });
      continue;
    }
    if (!wantProbe || p.probe === false) {
      // 不探测的通道：只在显式指定时启用，如实标注「未验证连通性」
      if (!forceId) {
        attempts.push({ id: p.id, label: p.label, free: p.free, result: 'skipped',
                        reason: '需海外代理/未做自动探测，用 VLM_PROVIDER 显式指定' });
        continue;
      }
      applyProvider(pp, key);
      attempts.push({ id: p.id, label: p.label, free: p.free, result: 'passed',
                      reason: '显式指定，未做连通性探测（如实标注未验证）' });
      return { ok: true, provider: p.id, model, attempts, reason: null };
    }
    const r = await probeOne(pp, key, CFG.probe.timeout_ms);
    attempts.push({ id: p.id, label: p.label, free: p.free,
                    result: r.ok ? 'passed' : 'failed', http: r.http,
                    latency_ms: r.latency_ms,
                    reason: r.ok ? `模型回答：${r.answer}` : r.reason });
    if (r.ok) {
      applyProvider(pp, key);
      writeCache(root, p.id);
      return { ok: true, provider: p.id, model, attempts, reason: null };
    }
  }

  return { ok: false, provider: null, model: null, attempts,
           reason: `全部 ${candidates.length} 个通道均不可用；详见 attempts（未配置 key / 429 / 网络受限）` };
}

function applyProvider(provider, key) {
  process.env.MIDSCENE_MODEL_BASE_URL = provider.base_url;
  process.env.MIDSCENE_MODEL_API_KEY = key;
  process.env.MIDSCENE_MODEL_NAME = provider.model;
  process.env.MIDSCENE_MODEL_FAMILY = provider.family;
  process.env.VLM_ACTIVE_PROVIDER = provider.id;
  // 免费模型常见瞬时拥堵（智谱 1305「访问量过大」），先让 SDK 自行退避重试；
  // 仍失败时由 run_self_healing.mjs 切换到备用 provider，不算产品缺陷。
  if (!process.env.MIDSCENE_MODEL_RETRY_COUNT) process.env.MIDSCENE_MODEL_RETRY_COUNT = '3';
  if (!process.env.MIDSCENE_MODEL_RETRY_INTERVAL) process.env.MIDSCENE_MODEL_RETRY_INTERVAL = '3000';
  applyNetwork(provider);
}

/** 给已有脚本用：四个变量是否齐备（不探测）。 */
export function hasModelConfig() {
  return MODEL_KEYS.every((k) => !!process.env[k]);
}
