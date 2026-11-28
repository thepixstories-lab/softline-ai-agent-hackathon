import test from 'node:test';
import assert from 'node:assert/strict';
import {
  SOURCES,
  normalizeUrl,
  isAllowedDocsUrl,
  isAllowedDeliveryUrl,
  isCrawlableDocsLink,
  classifyPage,
  shouldRetryStatus,
  parseRobotsTxt,
  isAllowedByRobots
} from '../softline_site_crawler.js';

test('normalizeUrl removes fragments, query strings and trailing slash', () => {
  assert.equal(
    normalizeUrl('https://docs.softline.com/ru-ru/checkout/?utm_source=test#section'),
    'https://docs.softline.com/ru-ru/checkout'
  );
});

test('docs URL scope accepts only the Russian help center on the approved host', () => {
  assert.equal(isAllowedDocsUrl('https://docs.softline.com/ru-ru'), true);
  assert.equal(isAllowedDocsUrl('https://docs.softline.com/ru-ru/checkout/article'), true);
  assert.equal(isAllowedDocsUrl('https://docs.softline.com/en-us/checkout'), false);
  assert.equal(isAllowedDocsUrl('https://store.softline.ru/ru-ru'), false);
  assert.equal(isAllowedDocsUrl('https://docs.softline.com.evil.example/ru-ru'), false);
});

test('delivery source is restricted to one exact page', () => {
  assert.equal(isAllowedDeliveryUrl(SOURCES.delivery.exactUrl), true);
  assert.equal(isAllowedDeliveryUrl('https://store.softline.ru/catalog/'), false);
  assert.equal(isAllowedDeliveryUrl('https://store.softline.ru/delivery_info/extra'), false);
});

test('crawlable docs links exclude files and external hosts', () => {
  assert.equal(isCrawlableDocsLink('/ru-ru/checkout/article'), true);
  assert.equal(isCrawlableDocsLink('/ru-ru/file.pdf'), false);
  assert.equal(isCrawlableDocsLink('https://store.softline.ru/delivery_info/'), false);
  assert.equal(isCrawlableDocsLink('mailto:support@softline.com'), false);
});

test('page type is inferred from URL depth', () => {
  assert.equal(classifyPage('https://docs.softline.com/ru-ru'), 'category_index');
  assert.equal(classifyPage('https://docs.softline.com/ru-ru/subscriptions'), 'category');
  assert.equal(classifyPage('https://docs.softline.com/ru-ru/subscriptions/account/password'), 'article');
  assert.equal(classifyPage(SOURCES.delivery.exactUrl, 'delivery'), 'delivery_info');
});

test('retry policy retries temporary HTTP errors only', () => {
  assert.equal(shouldRetryStatus(429), true);
  assert.equal(shouldRetryStatus(503), true);
  assert.equal(shouldRetryStatus(404), false);
  assert.equal(shouldRetryStatus(403), false);
});

test('robots parser reads sitemap and applies longest matching rule', () => {
  const robots = parseRobotsTxt(`
User-agent: *
Disallow: /private
Allow: /private/public
Sitemap: https://docs.softline.com/sitemap.xml
`);
  assert.equal(robots.sitemaps.length, 1);
  assert.equal(isAllowedByRobots('/ru-ru/article', robots), true);
  assert.equal(isAllowedByRobots('/private/article', robots), false);
  assert.equal(isAllowedByRobots('/private/public/article', robots), true);
});

test('robots parser supports wildcard rules and crawl-delay', () => {
  const robots = parseRobotsTxt(`
User-agent: *
Disallow: /private/*/draft$
Crawl-delay: 1.5
`);
  assert.equal(isAllowedByRobots('/private/team/draft', robots), false);
  assert.equal(isAllowedByRobots('/private/team/published', robots), true);
  assert.equal(robots.groups[0].crawlDelayMs, 1500);
});

let hasCheerio = true;
try {
  await import('cheerio');
} catch {
  hasCheerio = false;
}

test('extractPageData keeps article content and structured elements but removes navigation', {
  skip: !hasCheerio
}, async () => {
  const { extractPageData } = await import('../softline_site_crawler.js');
  const html = `<!doctype html>
    <html><head>
      <title>Тестовая статья</title>
      <meta name="description" content="Описание статьи">
      <link rel="canonical" href="https://docs.softline.com/ru-ru/demo/article">
      <script type="application/ld+json">{"@type":"Article","headline":"Тестовая статья"}</script>
    </head><body>
      <header>Глобальное меню</header>
      <nav>Лишняя навигация</nav>
      <main>
        <nav aria-label="breadcrumb"><a href="/ru-ru">Главная</a><span>Тест</span></nav>
        <article>
          <h1>Заголовок статьи</h1>
          <p>Основной текст статьи с <a href="/ru-ru/demo/related">внутренней ссылкой</a>.</p>
          <h2>Список</h2>
          <ul><li>Первый пункт</li><li>Второй пункт</li></ul>
          <table><tr><th>Параметр</th><th>Значение</th></tr><tr><td>Срок</td><td>5 дней</td></tr></table>
        </article>
      </main>
      <footer>Футер сайта</footer>
    </body></html>`;

  const page = await extractPageData(html, 'https://docs.softline.com/ru-ru/demo/article', 'docs');
  assert.equal(page.title, 'Тестовая статья');
  assert.equal(page.description, 'Описание статьи');
  assert.equal(page.canonical_url, 'https://docs.softline.com/ru-ru/demo/article');
  assert.match(page.content, /Основной текст статьи/);
  assert.doesNotMatch(page.content, /Глобальное меню|Футер сайта|Лишняя навигация/);
  assert.equal(page.headings[0].level, 1);
  assert.equal(page.lists[0].items.length, 2);
  assert.equal(page.tables[0].rows.length, 2);
  assert.equal(page.breadcrumbs.length, 2);
  assert.equal(page.internal_links.some((link) => link.url.endsWith('/ru-ru/demo/related')), true);
  assert.equal(page.json_ld[0]['@type'], 'Article');
});