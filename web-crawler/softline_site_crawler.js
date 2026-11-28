#!/usr/bin/env node

import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

export const SOURCES = {
  docs: {
    id: 'docs',
    startUrl: 'https://docs.softline.com/ru-ru',
    origin: 'https://docs.softline.com',
    pathPrefix: '/ru-ru',
    type: 'help_center'
  },
  delivery: {
    id: 'delivery',
    startUrl: 'https://store.softline.ru/delivery_info/',
    origin: 'https://store.softline.ru',
    exactUrl: 'https://store.softline.ru/delivery_info/',
    type: 'delivery_info'
  }
};

const DEFAULTS = {
  source: 'all',
  concurrency: 3,
  delayMs: 350,
  retries: 3,
  retryBaseMs: 1000,
  timeoutMs: 25000,
  maxPages: 10000,
  browser: 'auto',
  output: path.join(__dirname, 'output', 'softline_knowledge_base.json'),
  manifest: path.join(__dirname, 'output', 'manifest.json')
};

const RETRYABLE_STATUS_CODES = new Set([408, 425, 429, 500, 502, 503, 504]);
const ROBOTS_AGENT = 'softlinesupportcrawler/1.0';
const BLOCKED_PAGE_PATTERNS = [
  /verify\s+you\s+are\s+human/i,
  /checking\s+your\s+browser/i,
  /captcha\s+(?:challenge|verification|required)/i,
  /cloudflare.{0,80}challenge/i,
  /подтвердите,?\s+что\s+вы\s+не\s+робот/i
];

function log(level, message, details = undefined) {
  const timestamp = new Date().toISOString();
  const suffix = details ? ` ${JSON.stringify(details)}` : '';
  process.stdout.write(`[${timestamp}] [${level}] ${message}${suffix}\n`);
}

export function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export function normalizeUrl(input, baseUrl = undefined) {
  try {
    const url = baseUrl ? new URL(input, baseUrl) : new URL(input);
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return null;
    url.hash = '';
    url.search = '';
    url.hostname = url.hostname.toLowerCase();
    if (url.pathname.length > 1) url.pathname = url.pathname.replace(/\/+$/, '');
    return url.href;
  } catch {
    return null;
  }
}

export function isAllowedDocsUrl(input) {
  const normalized = normalizeUrl(input);
  if (!normalized) return false;
  const url = new URL(normalized);
  return url.origin === SOURCES.docs.origin &&
    (url.pathname === SOURCES.docs.pathPrefix || url.pathname.startsWith(`${SOURCES.docs.pathPrefix}/`));
}

export function isAllowedDeliveryUrl(input) {
  return normalizeUrl(input) === normalizeUrl(SOURCES.delivery.exactUrl);
}

export function isCrawlableDocsLink(input, baseUrl = SOURCES.docs.startUrl) {
  const normalized = normalizeUrl(input, baseUrl);
  if (!normalized || !isAllowedDocsUrl(normalized)) return false;
  const pathname = new URL(normalized).pathname;
  if (/\.(?:pdf|zip|rar|7z|png|jpe?g|gif|svg|webp|ico|css|js|map|xml|json|mp4|mp3|woff2?|ttf|eot)$/i.test(pathname)) {
    return false;
  }
  return true;
}

export function classifyPage(url, sourceId = 'docs') {
  if (sourceId === 'delivery') return 'delivery_info';
  const pathname = new URL(url).pathname.replace(/\/$/, '');
  const parts = pathname.split('/').filter(Boolean);
  if (parts.length <= 1) return 'category_index';
  if (parts.length === 2) return 'category';
  return 'article';
}

export function shouldRetryStatus(statusCode) {
  return RETRYABLE_STATUS_CODES.has(Number(statusCode));
}

function getRetryAfterMs(response, fallbackMs) {
  const value = response.headers.get('retry-after');
  if (!value) return fallbackMs;
  const seconds = Number(value);
  if (Number.isFinite(seconds)) return Math.max(fallbackMs, seconds * 1000);
  const dateMs = Date.parse(value);
  return Number.isFinite(dateMs) ? Math.max(fallbackMs, dateMs - Date.now()) : fallbackMs;
}

export function parseRobotsTxt(text) {
  const groups = [];
  const sitemaps = [];
  let current = null;
  let hasRules = false;

  for (const rawLine of String(text || '').split(/\r?\n/)) {
    const line = rawLine.split('#')[0].trim();
    if (!line) continue;
    const separator = line.indexOf(':');
    if (separator < 0) continue;
    const key = line.slice(0, separator).trim().toLowerCase();
    const value = line.slice(separator + 1).trim();

    if (key === 'sitemap') {
      if (value) sitemaps.push(value);
      continue;
    }
    if (key === 'user-agent') {
      if (!current || hasRules) {
        current = { agents: [], rules: [], crawlDelayMs: 0 };
        groups.push(current);
        hasRules = false;
      }
      current.agents.push(value.toLowerCase());
      continue;
    }
    if ((key === 'allow' || key === 'disallow') && current) {
      if (value !== '') current.rules.push({ type: key, path: value });
      hasRules = true;
    }
    if (key === 'crawl-delay' && current && Number.isFinite(Number(value))) {
      current.crawlDelayMs = Math.max(0, Number(value) * 1000);
      hasRules = true;
    }
  }

  return { groups, sitemaps };
}

function robotsRuleMatches(pathname, rulePath) {
  if (!rulePath) return false;
  const anchored = rulePath.endsWith('$');
  const source = anchored ? rulePath.slice(0, -1) : rulePath;
  const escaped = source.split('*').map((part) => part.replace(/[.+?^${}()|[\]\\]/g, '\\$&')).join('.*');
  try {
    return new RegExp(`^${escaped}${anchored ? '$' : ''}`).test(pathname);
  } catch {
    return pathname.startsWith(rulePath);
  }
}

export function isAllowedByRobots(pathname, robots, userAgent = ROBOTS_AGENT) {
  if (!robots?.groups?.length) return true;
  const normalizedAgent = userAgent.toLowerCase();
  const specific = robots.groups.filter((group) =>
    group.agents.some((agent) => agent !== '*' && normalizedAgent.includes(agent))
  );
  const applicable = specific.length ? specific : robots.groups.filter((group) => group.agents.includes('*'));
  if (!applicable.length) return true;
  const rules = applicable.flatMap((group) => group.rules)
    .filter((rule) => robotsRuleMatches(pathname, rule.path))
    .sort((a, b) => b.path.length - a.path.length);
  if (!rules.length) return true;
  const longest = rules[0].path.length;
  const equallySpecific = rules.filter((rule) => rule.path.length === longest);
  return equallySpecific.some((rule) => rule.type === 'allow');
}

function getRobotsDelay(robots) {
  const applicable = robots?.groups?.filter((group) =>
    group.agents.some((agent) => agent === '*' || ROBOTS_AGENT.includes(agent))
  ) || [];
  return Math.max(0, ...applicable.map((group) => group.crawlDelayMs || 0));
}

async function runThrottled(context, task) {
  return context.limiter(async () => {
    const scheduledStart = Math.max(Date.now(), context.nextRequestAt);
    context.nextRequestAt = scheduledStart + context.options.delayMs;
    await sleep(Math.max(0, scheduledStart - Date.now()));
    return task();
  });
}

function createLimiter(limit) {
  let active = 0;
  const queue = [];

  const runNext = () => {
    if (active >= limit || queue.length === 0) return;
    const job = queue.shift();
    active += 1;
    Promise.resolve()
      .then(job.task)
      .then(job.resolve, job.reject)
      .finally(() => {
        active -= 1;
        runNext();
      });
  };

  return (task) => new Promise((resolve, reject) => {
    queue.push({ task, resolve, reject });
    runNext();
  });
}

class HttpError extends Error {
  constructor(message, statusCode = null, url = null) {
    super(message);
    this.name = 'HttpError';
    this.statusCode = statusCode;
    this.url = url;
  }
}

function isCaptchaOrChallenge(html) {
  const sample = String(html || '').slice(0, 250000);
  return BLOCKED_PAGE_PATTERNS.some((pattern) => pattern.test(sample));
}

async function loadCheerio() {
  try {
    return await import('cheerio');
  } catch (error) {
    throw new Error('Не найдена зависимость cheerio. Выполните npm install.', { cause: error });
  }
}

function nodeText(node) {
  if (!node) return '';
  if (node.type === 'text') return node.data || '';
  if (!node.children) return '';
  return node.children.map(nodeText).join('');
}

const BLOCK_TAGS = new Set([
  'address', 'article', 'blockquote', 'dd', 'div', 'dl', 'dt', 'figcaption', 'figure',
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'li', 'main', 'ol', 'p', 'pre', 'section',
  'table', 'tr', 'ul'
]);

function extractNodeText(node) {
  if (!node) return '';
  if (node.type === 'text') return node.data || '';
  if (node.type !== 'tag' && node.type !== 'root') return '';

  const tag = (node.name || '').toLowerCase();
  if (['script', 'style', 'noscript', 'svg'].includes(tag)) return '';
  if (tag === 'br' || tag === 'hr') return '\n';

  const children = (node.children || []).map(extractNodeText).join('');
  if (tag === 'li') return `\n• ${children.trim()}\n`;
  if (tag === 'td' || tag === 'th') return ` ${children.trim()} |`;
  if (BLOCK_TAGS.has(tag)) return `\n${children}\n`;
  return children;
}

function cleanText(value) {
  return String(value || '')
    .replace(/\u00a0/g, ' ')
    .replace(/[\t\f\v ]+/g, ' ')
    .replace(/ *\n */g, '\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

function chooseContentRoot($) {
  const selectors = [
    'main', '[role="main"]', 'article', '.article-content', '.help-center-content',
    '.doc-content', '.page-content', '#main-content', '#content', '.main-content', '.content'
  ];
  let best = null;
  let bestScore = -1;

  for (const selector of selectors) {
    $(selector).each((_, element) => {
      const candidate = $(element);
      const textLength = cleanText(candidate.text()).length;
      if (textLength < 80) return;
      const headings = candidate.find('h1,h2,h3,h4,h5,h6').length;
      const lists = candidate.find('ul,ol').length;
      const tables = candidate.find('table').length;
      const score = textLength + headings * 120 + lists * 35 + tables * 100;
      if (score > bestScore) {
        best = candidate;
        bestScore = score;
      }
    });
  }

  if (best) return best;

  const h1 = $('h1').first();
  return $('body').length ? $('body') : $.root();
}

function removeNonContent($root) {
  $root.find([
    'script', 'style', 'noscript', 'iframe', 'svg', 'canvas', 'button', 'input', 'select',
    'textarea', 'form', 'header', 'footer', 'nav', '[role="navigation"]',
    '[aria-hidden="true"]', '.cookie', '.cookies', '.cookie-banner', '.feedback',
    '.rating', '.search-box', '.sidebar', '.table-of-contents', '.toc', '.pagination',
    '.social-share', '.share-buttons', '.catalog-menu', '.mega-menu', '.main-menu',
    '.site-nav', '.top-menu', '.mobile-menu', '.menu-panel', '.menu-overlay',
    '.header-menu', '.footer-menu'
  ].join(',')).remove();
  return $root;
}

function extractLists($, $root) {
  const lists = [];
  $root.find('ul,ol').each((_, element) => {
    const list = $(element);
    if (list.parents('ul,ol').length) return;
    const items = [];
    list.children('li').each((__, item) => {
      const text = cleanText($(item).text());
      if (text) items.push(text);
    });
    if (items.length) lists.push({ type: (element.name || element.tagName || '').toLowerCase(), items });
  });
  return lists;
}

function extractTables($, $root) {
  const tables = [];
  $root.find('table').each((_, tableElement) => {
    const rows = [];
    $(tableElement).find('tr').each((__, rowElement) => {
      const cells = [];
      $(rowElement).children('th,td').each((___, cellElement) => {
        cells.push(cleanText($(cellElement).text()));
      });
      if (cells.some(Boolean)) rows.push(cells);
    });
    if (rows.length) tables.push({ rows });
  });
  return tables;
}

function extractBreadcrumbs($, currentPageUrl) {
  const selectors = [
    'nav[aria-label*="breadcrumb" i]', '[aria-label*="breadcrumb" i]',
    '.breadcrumb', '.breadcrumbs', '[class*="breadcrumb"]'
  ];
  for (const selector of selectors) {
    const element = $(selector).first();
    if (element.length) {
      const items = [];
      element.find('a,span,li').each((_, item) => {
        const text = cleanText($(item).text());
        if (text && (items.length === 0 || items[items.length - 1].text !== text)) {
          const href = $(item).attr('href');
          items.push({ text, url: href ? normalizeUrl(href, currentPageUrl) : null });
        }
      });
      if (items.length) return items;
      const text = cleanText(element.text());
      if (text) return [{ text, url: null }];
    }
  }
  return [];
}

function extractJsonLd($) {
  const items = [];
  $('script[type="application/ld+json"]').each((_, element) => {
    const raw = $(element).contents().text().trim();
    if (!raw) return;
    try {
      items.push(JSON.parse(raw));
    } catch {
      items.push({ _parse_error: true, raw });
    }
  });
  return items;
}

function extractLinks($, root, sourceId, currentPageUrl) {
  const source = SOURCES[sourceId];
  const links = [];
  const seen = new Set();
  root.find('a[href]').each((_, element) => {
    const rawHref = $(element).attr('href');
    const href = normalizeUrl(rawHref, currentPageUrl || source.startUrl);
    if (!href || seen.has(href)) return;
    seen.add(href);
    const url = new URL(href);
    const sameOrigin = url.origin === source.origin;
    if (!sameOrigin) return;
    const nofollow = String($(element).attr('rel') || '').toLowerCase().split(/\s+/).includes('nofollow');
    const crawlable = sourceId === 'docs'
      ? isCrawlableDocsLink(href, currentPageUrl || source.startUrl) && !nofollow
      : isAllowedDeliveryUrl(href);
    links.push({
      url: href,
      text: cleanText($(element).text()),
      title: $(element).attr('title') || null,
      rel: $(element).attr('rel') || null,
      internal: sameOrigin,
      crawlable
    });
  });
  return links;
}

export async function extractPageData(html, url, sourceId = 'docs', extractedAt = new Date().toISOString()) {
  const cheerio = await loadCheerio();
  const $ = cheerio.load(html);
  const source = SOURCES[sourceId];
  const contentRoot = chooseContentRoot($);
  const breadcrumbs = extractBreadcrumbs($, url);
  const jsonLd = extractJsonLd($);

  const canonicalRaw = $('link[rel="canonical"]').first().attr('href');
  const canonicalUrl = canonicalRaw ? normalizeUrl(canonicalRaw, url) : null;
  const title = cleanText($('title').first().text()) || cleanText(contentRoot.find('h1').first().text()) || null;
  const description = $('meta[name="description" i]').attr('content')?.trim() || null;

  const cleanedRoot = removeNonContent(contentRoot.clone());
  const links = extractLinks($, cleanedRoot, sourceId, url);
  const headings = [];
  cleanedRoot.find('h1,h2,h3,h4,h5,h6').each((_, element) => {
    const text = cleanText($(element).text());
    const tagName = element.name || element.tagName || '';
    if (text && /^h[1-6]$/i.test(tagName)) headings.push({ level: Number(tagName.slice(1)), text });
  });

  const content = cleanText(extractNodeText(cleanedRoot.get(0)));
  const lists = extractLists($, cleanedRoot);
  const tables = extractTables($, cleanedRoot);

  return {
    url,
    canonical_url: canonicalUrl,
    title,
    description,
    headings,
    content,
    lists,
    tables,
    breadcrumbs,
    internal_links: links,
    json_ld: jsonLd,
    page_type: classifyPage(url, sourceId),
    source: source.type,
    extracted_at: extractedAt,
    status: 'success',
    http_status: null,
    attempts: 0,
    error: null
  };
}

function looksLikeClientRenderedPage(html) {
  const stripped = String(html || '').replace(/<script[\s\S]*?<\/script>/gi, ' ').replace(/<style[\s\S]*?<\/style>/gi, ' ');
  const textLength = cleanText(stripped.replace(/<[^>]+>/g, ' ')).length;
  const linkCount = (stripped.match(/<a\b/gi) || []).length;
  const appRoot = /id=["'](?:app|root|__next)["']/i.test(stripped) || /__NEXT_DATA__|__NUXT__/i.test(html);
  return appRoot && textLength < 350 && linkCount < 5;
}

function createBrowserHolder() {
  let browserPromise;
  return {
    async render(url, timeoutMs) {
      if (!browserPromise) {
        browserPromise = import('playwright').then(({ chromium }) => chromium.launch({ headless: true }));
      }
      const browser = await browserPromise;
      const page = await browser.newPage({ userAgent: 'SoftlineSupportCrawler/1.0 (+public documentation export)' });
      try {
        const response = await page.goto(url, { waitUntil: 'domcontentloaded', timeout: timeoutMs });
        await page.waitForLoadState('networkidle', { timeout: Math.min(timeoutMs, 8000) }).catch(() => {});
        return { html: await page.content(), statusCode: response?.status() ?? 200, finalUrl: page.url() };
      } finally {
        await page.close();
      }
    },
    async close() {
      if (browserPromise) {
        try { await (await browserPromise).close(); } catch {}
      }
    }
  };
}

async function fetchText(url, context, { retries = context.options.retries } = {}) {
  let lastError;
  let lastAttempt = 0;
  for (let attempt = 1; attempt <= retries + 1; attempt += 1) {
    lastAttempt = attempt;
    try {
      const response = await runThrottled(context, () => fetch(url, {
        redirect: 'follow',
        headers: {
          'User-Agent': 'SoftlineSupportCrawler/1.0 (+public documentation export)',
          'Accept': 'text/html,application/xhtml+xml,application/xml,text/xml;q=0.9,*/*;q=0.8',
          'Accept-Language': 'ru-RU,ru;q=0.9,en;q=0.5'
        },
        signal: AbortSignal.timeout(context.options.timeoutMs)
      }));

      if (!response.ok) {
        const error = new HttpError(`HTTP ${response.status} ${response.statusText}`, response.status, url);
        if (shouldRetryStatus(response.status) && attempt <= retries) {
          const fallbackMs = context.options.retryBaseMs * (2 ** (attempt - 1));
          await sleep(getRetryAfterMs(response, fallbackMs));
          continue;
        }
        throw error;
      }
      return { text: await response.text(), statusCode: response.status, finalUrl: response.url, attempts: attempt };
    } catch (error) {
      lastError = error;
      const retryable = !(error instanceof HttpError) || shouldRetryStatus(error.statusCode);
      if (!retryable || attempt > retries) break;
      await sleep(context.options.retryBaseMs * (2 ** (attempt - 1)));
    }
  }
  if (lastError instanceof Error) {
    lastError.attempts = lastAttempt;
    throw lastError;
  }
  throw new Error(`Не удалось загрузить ${url}`);
}

async function fetchPageHtml(url, context) {
  const result = await fetchText(url, context);
  if (context.options.browser === 'off') return result;
  if (context.options.browser === 'on' || (context.options.browser === 'auto' && looksLikeClientRenderedPage(result.text))) {
    try {
      const rendered = await runThrottled(context, () => context.browserHolder.render(url, context.options.timeoutMs));
      if (rendered.statusCode >= 200 && rendered.statusCode < 400) {
        return { text: rendered.html, statusCode: rendered.statusCode, finalUrl: rendered.finalUrl, attempts: result.attempts, rendered: true };
      }
      throw new HttpError(`Browser navigation returned HTTP ${rendered.statusCode}`, rendered.statusCode, url);
    } catch (error) {
      if (context.options.browser === 'on') throw error;
      context.warnings.push({ url, message: `Playwright недоступен или не смог отрисовать страницу; использован исходный HTML: ${error.message}` });
    }
  }
  return result;
}

async function fetchRobots(source, context) {
  const robotsUrl = new URL('/robots.txt', source.origin).href;
  try {
    const response = await fetchText(robotsUrl, context, { retries: 1 });
    if (isCaptchaOrChallenge(response.text)) {
      context.warnings.push({ url: robotsUrl, message: 'robots.txt вернул страницу проверки доступа; обход домена остановлен.' });
      return { groups: [], sitemaps: [], blocked: true, block_reason: 'robots.txt вернул challenge/CAPTCHA' };
    }
    return parseRobotsTxt(response.text);
  } catch (error) {
    context.warnings.push({ url: robotsUrl, message: `Не удалось прочитать robots.txt: ${error.message}` });
    return { groups: [], sitemaps: [], blocked: [401, 403, 429].includes(error.statusCode), block_reason: error.message };
  }
}

async function readSitemap(sitemapUrl, context, robots, depth = 0, visited = new Set()) {
  const normalized = normalizeUrl(sitemapUrl);
  if (!normalized || visited.has(normalized) || depth > 2) return [];
  if (new URL(normalized).origin !== SOURCES.docs.origin) return [];
  if (!isAllowedByRobots(new URL(normalized).pathname, robots)) {
    context.warnings.push({ url: normalized, message: 'Sitemap запрещён правилами robots.txt и пропущен.' });
    return [];
  }
  visited.add(normalized);

  try {
    const response = await fetchText(normalized, context, { retries: 1 });
    if (isCaptchaOrChallenge(response.text)) throw new Error('Sitemap вернул challenge/CAPTCHA; обход не выполнялся.');
    const cheerio = await loadCheerio();
    const $ = cheerio.load(response.text, { xmlMode: true });
    const locations = $('loc').map((_, element) => $(element).text().trim()).get().filter(Boolean);
    const isIndex = $('sitemapindex').length > 0;
    if (isIndex) {
      const nested = await Promise.all(locations.map((location) => readSitemap(location, context, robots, depth + 1, visited)));
      return nested.flat();
    }
    return locations.map((location) => normalizeUrl(location)).filter((url) => url && isCrawlableDocsLink(url));
  } catch (error) {
    context.warnings.push({ url: normalized, message: `Ошибка чтения sitemap: ${error.message}` });
    return [];
  }
}

async function discoverSitemapUrls(context, robots) {
  const candidates = [
    ...robots.sitemaps,
    `${SOURCES.docs.origin}/sitemap.xml`,
    `${SOURCES.docs.origin}/sitemap_index.xml`,
    `${SOURCES.docs.origin}/sitemap-index.xml`
  ];
  const sitemapPages = new Set();
  const visitedSitemaps = new Set();
  for (const candidate of candidates) {
    const urls = await readSitemap(candidate, context, robots, 0, visitedSitemaps);
    for (const url of urls) sitemapPages.add(url);
  }
  return [...sitemapPages];
}

function createPageErrorRecord(url, sourceId, error, attempts = 0) {
  return {
    url,
    canonical_url: null,
    title: null,
    description: null,
    headings: [],
    content: '',
    lists: [],
    tables: [],
    breadcrumbs: [],
    internal_links: [],
    json_ld: [],
    page_type: classifyPage(url, sourceId),
    source: SOURCES[sourceId].type,
    extracted_at: new Date().toISOString(),
    status: 'failed',
    http_status: error?.statusCode ?? null,
    attempts: error?.attempts ?? attempts,
    error: error?.message || String(error)
  };
}

async function processPage(url, sourceId, context, robots = null) {
  const pathname = new URL(url).pathname;
  if (robots && !isAllowedByRobots(pathname, robots)) {
    const error = new Error('URL запрещён правилами robots.txt; страница не запрашивалась.');
    return createPageErrorRecord(url, sourceId, error, 0);
  }

  try {
    const response = await fetchPageHtml(url, context);
    const finalUrl = normalizeUrl(response.finalUrl);
    if (sourceId === 'docs' && finalUrl && !isAllowedDocsUrl(finalUrl)) {
      throw new Error(`Страница перенаправлена за пределы разрешённого справочного центра: ${response.finalUrl}`);
    }
    if (sourceId === 'delivery' && finalUrl && !isAllowedDeliveryUrl(finalUrl)) {
      throw new Error(`Страница доставки перенаправлена на другой URL: ${response.finalUrl}`);
    }
    if (isCaptchaOrChallenge(response.text)) {
      throw new Error('Похоже, сервер вернул CAPTCHA или challenge. Обход ограничений не выполнялся.');
    }

    const record = await extractPageData(response.text, url, sourceId);
    record.http_status = response.statusCode;
    record.attempts = response.attempts;
    if (response.rendered) record.rendered_with_browser = true;
    return record;
  } catch (error) {
    return createPageErrorRecord(url, sourceId, error, error?.attempts ?? 0);
  }
}

async function crawlDocs(context) {
  log('INFO', 'Читаю robots.txt справочного центра.');
  const robots = await fetchRobots(SOURCES.docs, context);
  context.options.delayMs = Math.max(context.options.delayMs, getRobotsDelay(robots));
  if (robots.blocked) {
    const page = createPageErrorRecord(SOURCES.docs.startUrl, 'docs', new Error(`Обход остановлен: robots.txt недоступен с HTTP-ограничением (${robots.block_reason}).`));
    return { pages: [page], discovered_urls: [SOURCES.docs.startUrl], sitemap_urls: [], pending_urls: [], truncated: false, robots_checked: true };
  }
  const sitemapUrls = await discoverSitemapUrls(context, robots);
  log('INFO', 'Результат поиска sitemap.', { sitemap_pages: sitemapUrls.length });

  const queue = [SOURCES.docs.startUrl, ...sitemapUrls];
  const queued = new Set();
  const processed = new Set();
  const pages = [];
  const discovered = new Set();
  const pending = [];

  for (const item of queue) {
    const normalized = normalizeUrl(item);
    if (normalized && isCrawlableDocsLink(normalized)) {
      discovered.add(normalized);
      if (!queued.has(normalized)) {
        queued.add(normalized);
        pending.push(normalized);
      }
    }
  }

  while (pending.length && processed.size < context.options.maxPages) {
    const remaining = context.options.maxPages - processed.size;
    const batch = pending.splice(0, Math.min(context.options.concurrency, remaining));
    const batchResults = await Promise.all(batch.map(async (url) => {
      log('INFO', 'Обрабатываю страницу справочного центра.', { url });
      const page = await processPage(url, 'docs', context, robots);
      return { url, page };
    }));

    for (const { url, page } of batchResults) {
      if (processed.has(url)) continue;
      processed.add(url);
      pages.push(page);
      if (page.status === 'success') {
        for (const link of page.internal_links) {
          if (!link.crawlable) continue;
          const nextUrl = normalizeUrl(link.url);
          if (!nextUrl || queued.has(nextUrl) || processed.has(nextUrl)) continue;
          queued.add(nextUrl);
          discovered.add(nextUrl);
          pending.push(nextUrl);
        }
      }
    }
  }

  const notProcessed = pending.length;
  return {
    pages,
    discovered_urls: [...discovered].sort(),
    sitemap_urls: sitemapUrls,
    pending_urls: pending,
    truncated: notProcessed > 0,
    robots_checked: true
  };
}

async function crawlDelivery(context) {
  const url = SOURCES.delivery.exactUrl;
  log('INFO', 'Проверяю robots.txt магазина; содержательные страницы магазина не обнаруживаются и не обходятся.');
  const robots = await fetchRobots(SOURCES.delivery, context);
  context.options.delayMs = Math.max(context.options.delayMs, getRobotsDelay(robots));
  log('INFO', 'Отдельно обрабатываю единственную разрешённую страницу доставки.', { url });
  // No links are followed from this page. Its internal links are data only.
  const page = robots.blocked
    ? createPageErrorRecord(url, 'delivery', new Error(`Обход остановлен: robots.txt недоступен с HTTP-ограничением (${robots.block_reason}).`))
    : await processPage(url, 'delivery', context, robots);
  return {
    pages: [page],
    discovered_urls: [url],
    sitemap_urls: [],
    pending_urls: [],
    truncated: false,
    robots_checked: true
  };
}

function summarizePages(pages) {
  const successful = pages.filter((page) => page.status === 'success').length;
  const failed = pages.length - successful;
  return { total_pages: pages.length, successful_pages: successful, failed_pages: failed };
}

function parseArgs(argv) {
  const options = { ...DEFAULTS };
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    const [key, inlineValue] = arg.split('=', 2);
    const readValue = () => inlineValue ?? argv[++index];
    if (key === '--source') options.source = readValue();
    else if (key === '--concurrency') options.concurrency = Number(readValue());
    else if (key === '--delay-ms') options.delayMs = Number(readValue());
    else if (key === '--retries') options.retries = Number(readValue());
    else if (key === '--retry-base-ms') options.retryBaseMs = Number(readValue());
    else if (key === '--timeout-ms') options.timeoutMs = Number(readValue());
    else if (key === '--max-pages') options.maxPages = Number(readValue());
    else if (key === '--output') options.output = path.resolve(readValue());
    else if (key === '--manifest') options.manifest = path.resolve(readValue());
    else if (key === '--browser') options.browser = readValue();
    else if (key === '--help' || key === '-h') options.help = true;
    else throw new Error(`Неизвестный аргумент: ${arg}`);
  }

  if (!['all', 'docs', 'delivery'].includes(options.source)) throw new Error('--source: допустимы all, docs, delivery');
  if (!['auto', 'on', 'off'].includes(options.browser)) throw new Error('--browser: допустимы auto, on, off');
  for (const key of ['concurrency', 'delayMs', 'retries', 'retryBaseMs', 'timeoutMs', 'maxPages']) {
    if (!Number.isFinite(options[key]) || options[key] < 0) throw new Error(`Некорректное значение параметра ${key}`);
  }
  if (options.concurrency < 1 || options.maxPages < 1) throw new Error('concurrency и maxPages должны быть не меньше 1');
  return options;
}

function printHelp() {
  process.stdout.write(`\nSoftline Website Crawler\n\n` +
    `Запуск:\n  npm start -- [параметры]\n\n` +
    `Параметры:\n` +
    `  --source all|docs|delivery  Источники (по умолчанию all)\n` +
    `  --concurrency N             Одновременные запросы (по умолчанию 3)\n` +
    `  --delay-ms N                Минимальный интервал между стартами запросов (350)\n` +
    `  --retries N                 Повторные попытки (3)\n` +
    `  --max-pages N               Ограничение страниц справки (10000)\n` +
    `  --browser auto|on|off        Playwright fallback / принудительно / отключить (auto)\n` +
    `  --output PATH               Путь к JSON-выгрузке\n` +
    `  --manifest PATH             Путь к manifest.json\n` +
    `  --help                      Показать справку\n\n` +
    `Для --browser on установите Playwright отдельно: npm install playwright && npx playwright install chromium\n\n`);
}

async function writeJson(filePath, data) {
  await fs.mkdir(path.dirname(filePath), { recursive: true });
  const tempPath = `${filePath}.tmp`;
  await fs.writeFile(tempPath, `${JSON.stringify(data, null, 2)}\n`, 'utf8');
  await fs.rename(tempPath, filePath);
}

export async function runCrawler(options = {}) {
  const mergedOptions = { ...DEFAULTS, ...options };
  const context = {
    options: mergedOptions,
    limiter: createLimiter(mergedOptions.concurrency),
    nextRequestAt: 0,
    warnings: [],
    browserHolder: createBrowserHolder()
  };

  const sourceResults = {};
  const allPages = [];
  try {
    if (mergedOptions.source === 'all' || mergedOptions.source === 'docs') {
      sourceResults.docs = await crawlDocs(context);
      allPages.push(...sourceResults.docs.pages);
    }
    if (mergedOptions.source === 'all' || mergedOptions.source === 'delivery') {
      sourceResults.delivery = await crawlDelivery(context);
      allPages.push(...sourceResults.delivery.pages);
    }
  } finally {
    await context.browserHolder.close();
  }

  const processedSummary = summarizePages(allPages);
  const totalDiscovered = Object.values(sourceResults).reduce((sum, result) => sum + result.discovered_urls.length, 0);
  const summary = { ...processedSummary, total_pages: totalDiscovered };
  const exportData = {
    metadata: {
      export_date: new Date().toISOString(),
      ...summary,
      pending_pages: Object.values(sourceResults).reduce((sum, result) => sum + result.pending_urls.length, 0),
      truncated: Object.values(sourceResults).some((result) => result.truncated),
      sources: Object.keys(sourceResults)
    },
    pages: allPages
  };

  const manifest = {
    metadata: {
      export_date: exportData.metadata.export_date,
      ...summary,
      pending_pages: exportData.metadata.pending_pages,
      truncated: exportData.metadata.truncated
    },
    source_results: sourceResults,
    warnings: context.warnings,
    errors: allPages.filter((page) => page.status === 'failed').map((page) => ({
      url: page.url,
      http_status: page.http_status,
      attempts: page.attempts,
      error: page.error
    })),
    configuration: {
      source: mergedOptions.source,
      concurrency: mergedOptions.concurrency,
      delay_ms: mergedOptions.delayMs,
      retries: mergedOptions.retries,
      timeout_ms: mergedOptions.timeoutMs,
      max_pages: mergedOptions.maxPages,
      browser: mergedOptions.browser
    }
  };

  await writeJson(mergedOptions.output, exportData);
  await writeJson(mergedOptions.manifest, manifest);
  log('INFO', 'Выгрузка завершена.', {
    ...summary,
    pending_pages: exportData.metadata.pending_pages,
    output: mergedOptions.output,
    manifest: mergedOptions.manifest
  });
  return { exportData, manifest };
}

async function main() {
  try {
    const options = parseArgs(process.argv.slice(2));
    if (options.help) return printHelp();
    await runCrawler(options);
  } catch (error) {
    log('ERROR', error.message);
    process.exitCode = 1;
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  await main();
}