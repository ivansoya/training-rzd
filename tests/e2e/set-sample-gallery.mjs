// Настоящий SampleGallery на 2000 train + 400 val: плитки грузят превью, в DOM только видимые ряды. API подменён.
import { chromium, expect } from '@playwright/test';
import { mkdir } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';

const TRAIN = 2000;
const VAL = 400;
const browser = await chromium.launch({ channel: 'chrome' });
const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
const base = process.env.BASE || 'http://127.0.0.1:5181';
const out = new URL('./test-results/set-sample-gallery/', import.meta.url);
const shot = (name) => page.screenshot({ path: fileURLToPath(new URL(name, out)) });
const errors = [];
const files = [];
const served = { train: 0, val: 0 };
page.on('pageerror', (e) => errors.push(e.stack || e.message));

// Шумный JPEG весит как кадр с камеры, а не как заливка: браузеру есть что распаковывать
async function jpeg(width, height) {
  const url = await page.evaluate(([w, h]) => {
    const c = document.createElement('canvas');
    c.width = w; c.height = h;
    const ctx = c.getContext('2d');
    const img = ctx.createImageData(w, h);
    for (let i = 0; i < img.data.length; i += 4) {
      const v = (Math.random() * 255) | 0;
      img.data[i] = v; img.data[i + 1] = (v + 60) % 255; img.data[i + 2] = 255 - v; img.data[i + 3] = 255;
    }
    ctx.putImageData(img, 0, 0);
    return c.toDataURL('image/jpeg', 0.85);
  }, [width, height]);
  return Buffer.from(url.split(',')[1], 'base64');
}

// Контур на 120 точек — как у Искры, где в среднем 124 точки на кадр
const ring = Array.from({ length: 120 }, (_, k) => [960 + 300 * Math.cos(k / 19), 700 + 200 * Math.sin(k / 19)]);
const sample = (split, i) => ({
  file: `images/${split}/${split}-${i}.jpg`, name: `${split}-${i}.jpg`, split, objects: 2, image_id: `img-${split}-${i}`,
  source_name: `${split}-${String(i).padStart(5, '0')}.jpg`, width: 1920, height: 1400, hardlink: false,
  sid: i % 2 ? '0' : '', ops: i % 2 ? ['Rotate'] : [],
  boxes: [
    { kind: 'bbox', x: 200, y: 300, w: 400, h: 300, class_index: 0, name: 'Вагон', color: '#f0bd58' },
    { kind: 'polygon', parts: [ring], x: 660, y: 500, w: 600, h: 400, class_index: 1, name: 'Борщевик', color: '#8bd17c' },
  ],
});
const all = { train: Array.from({ length: TRAIN }, (_, i) => sample('train', i)), val: Array.from({ length: VAL }, (_, i) => sample('val', i)) };
const classes = [
  { export_id: 0, name: 'Вагон', color: '#f0bd58', train: TRAIN, val: VAL, annotations: TRAIN + VAL },
  { export_id: 1, name: 'Борщевик', color: '#8bd17c', train: TRAIN, val: VAL, annotations: TRAIN + VAL },
];
const tally = { train: TRAIN, val: VAL, orig: (TRAIN + VAL) / 2, copy: (TRAIN + VAL) / 2, empty: 0 };

try {
  await mkdir(out, { recursive: true });
  const full = await jpeg(1920, 1400);
  const small = await jpeg(320, 233);
  await page.addInitScript(() => {
    window.__long = [];
    new PerformanceObserver((list) => { for (const e of list.getEntries()) window.__long.push(e.duration); })
      .observe({ type: 'longtask', buffered: true });
  });
  await page.route('**/api/**', (route) => {
    const u = new URL(route.request().url());
    const path = u.pathname;
    if (!path.startsWith('/api/')) return route.continue();
    if (path === '/api/projects/test/trainsets/s1/file') {
      const thumb = u.searchParams.get('thumb') === '1';
      files.push({ path: u.searchParams.get('path'), thumb });
      return route.fulfill({ contentType: 'image/jpeg', body: thumb ? small : full,
        headers: { 'Cache-Control': 'private, max-age=31536000, immutable' } });
    }
    if (path === '/api/projects/test/trainsets/s1/samples') {
      const split = u.searchParams.get('split');
      const rows = split ? all[split] : [...all.train, ...all.val];
      const offset = Number(u.searchParams.get('offset') || 0);
      const limit = Number(u.searchParams.get('limit') || 60);
      if (split) served[split] = Math.max(served[split], Math.min(rows.length, offset + limit));
      return route.fulfill({ json: { set: {}, classes, warnings: [], total: TRAIN + VAL, tally, built: null, role: 'admin',
        matched: rows.length, samples: rows.slice(offset, offset + limit) } });
    }
    if (path === '/api/aug/catalogue') return route.fulfill({ json: { nodes: [{ op: 'Rotate', name: 'Поворот' }] } });
    return route.fulfill({ json: {} });
  });
  await page.route('**/set-gallery-test*', (route) => route.fulfill({ contentType: 'text/html', body: `
    <html lang="ru"><meta charset="utf-8"><div id="root"></div><script type="module">
    import RefreshRuntime from '/@react-refresh'; RefreshRuntime.injectIntoGlobalHook(window);
    window.$RefreshReg$ = () => {}; window.$RefreshSig$ = () => (type) => type; window.__vite_plugin_react_preamble_installed__ = true;
    const { default: React } = await import('/node_modules/.vite/deps/react.js');
    const { default: ReactDOM } = await import('/node_modules/.vite/deps/react-dom_client.js');
    // Тот же адрес модуля, что у приложения (с ?v=): иначе у Link просмотрщика нет контекста роутера
    const lbx = await (await fetch('/src/components/mag/sets/SampleLightbox.tsx')).text();
    const routerUrl = /from "(\\/node_modules\\/\\.vite\\/deps\\/react-router-dom\\.js[^"]*)"/.exec(lbx)[1];
    const { MemoryRouter } = await import(routerUrl);
    const { SampleGallery } = await import('/src/components/mag/sets/SampleGallery.tsx');
    for (const file of ['common','tokens','ui','layout','editor']) await import('/src/styles/' + file + '.css');
    const h = React.createElement;
    const classes = ${JSON.stringify(classes)};
    const tally = ${JSON.stringify(tally)};
    ReactDOM.createRoot(document.getElementById('root')).render(h(MemoryRouter, null,
      h('div', { className: 'page ts' }, h('div', { className: 'ts-two' },
        h('div', { className: 'ts-main' }, h(SampleGallery, { code: 'test', setId: 's1', classes, tally })),
        h('aside', null)))));
    </script></html>` }));

  await page.goto(base + '/set-gallery-test');
  const group = (part) => page.locator('.fr-g').filter({ has: page.locator('.fr-gt b', { hasText: new RegExp(`^${part}$`) }) });
  const train = group('train');
  await expect(train.locator('.fr-tile:not(.fr-more)').first()).toBeVisible();
  await page.waitForTimeout(500);
  const firstScreen = { requests: files.length, full: files.filter((f) => !f.thumb).length };
  await shot('1-first-screen.png');
  // val ниже первого экрана: его плитки появляются, когда до него докрутили
  await group('val').locator('.fr-gh').scrollIntoViewIfNeeded();
  await expect(group('val').locator('.fr-tile:not(.fr-more)').first()).toBeVisible();

  // Весь train кнопкой «показать ещё»: 60 + 200 × 10
  const loadStart = await page.evaluate(() => window.__long.length);
  const t0 = Date.now();
  while (served.train < TRAIN) {
    await train.locator('.fr-in > :first-child').evaluate((el) => el.scrollIntoView({ block: 'end' }));
    const more = train.locator('.fr-more');
    await expect(more).toBeVisible();
    await Promise.all([page.waitForResponse((r) => r.url().includes('/samples') && r.url().includes('offset=')), more.click()]);
    await expect(train.locator('.fr-gh')).not.toContainText('загружаю');
  }
  const loadMs = Date.now() - t0;
  const loadLong = await page.evaluate((from) => window.__long.slice(from).reduce((a, b) => a + b, 0), loadStart);
  await expect(train.locator('.fr-more')).toHaveCount(0);

  // Прокрутка вверх по всему train колесом — сколько главный поток стоял
  await page.mouse.move(500, 450);
  const scrollStart = await page.evaluate(() => window.__long.length);
  for (let k = 0; k < 40; k++) { await page.mouse.wheel(0, -1500); await page.waitForTimeout(30); }
  await page.waitForTimeout(500);
  const scrollLong = await page.evaluate((from) => window.__long.slice(from).reduce((a, b) => a + b, 0), scrollStart);
  const dom = await page.locator('.ts-gal .fr-tile').count();
  const svg = await page.locator('.ts-gal .fr-tile svg').count();
  const report = { firstScreen, loadMs, loadLongMs: Math.round(loadLong), scrollLongMs: Math.round(scrollLong),
    tilesInDom: dom, svgInDom: svg, fileRequests: files.length, fullRequests: files.filter((f) => !f.thumb).length };
  console.log('set-sample-gallery:', JSON.stringify(report));

  // Плитки — превью, а не образцы в полный размер
  expect(firstScreen.full, 'полные файлы на первом экране').toBe(0);
  expect(report.fullRequests, 'полные файлы в сетке').toBe(0);
  // В DOM только окно, а не все 2400
  expect(dom).toBeLessThan(200);

  // Конец train на месте: последний образец виден после прокрутки к нему
  await train.locator('.fr-in > :first-child').evaluate((el) => el.scrollIntoView({ block: 'end' }));
  await expect(train.locator('.fr-name', { hasText: /^train-01999$/ })).toBeVisible();
  await expect(train.locator('.fr-name', { hasText: /^train-00000$/ })).toHaveCount(0);
  await shot('2-train-end.png');

  // Просмотр поверх — полный образец, стрелка идёт дальше
  await train.locator('.fr-tile:not(.fr-more)').last().click();
  const box = page.locator('.ts-lbx');
  await expect(box).toBeVisible();
  await expect(box.locator('.ts-shot img')).toHaveAttribute('src', /path=images%2Ftrain%2Ftrain-\d+\.jpg$/);
  await expect.poll(() => files.some((f) => !f.thumb)).toBe(true);
  await page.keyboard.press('ArrowLeft');
  await expect(box.locator('.lbx-h')).toContainText('из');
  await shot('3-lightbox.png');
  await page.keyboard.press('Escape');
  await expect(box).toHaveCount(0);

  // Начало train снова на месте после прокрутки наверх (заголовок липкий — крутим к сетке)
  await train.locator('.fr-in > :first-child').evaluate((el) => el.scrollIntoView({ block: 'start' }));
  await expect(train.locator('.fr-name', { hasText: /^train-00000$/ })).toBeVisible();

  expect(errors, errors.join('\n')).toEqual([]);
  console.log('set-sample-gallery: ok');
} catch (e) {
  if (errors.length) console.log('Ошибки страницы:\n' + errors.join('\n---\n'));
  await shot('fail.png').catch(() => {});
  throw e;
} finally {
  await browser.close();
}
