// Настоящий FrameGroup галереи кадров проекта на 500 кадрах: окно рядов, «показать ещё», «показать все». API подменён.
import { chromium, expect } from '@playwright/test';
import { mkdir } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';

const TOTAL = 500;
const browser = await chromium.launch({ channel: 'chrome' });
const page = await browser.newPage({ viewport: { width: 1300, height: 900 } });
const base = process.env.BASE || 'http://127.0.0.1:5181';
const out = new URL('./test-results/frame-group-window/', import.meta.url);
const shot = (name) => page.screenshot({ path: fileURLToPath(new URL(name, out)) });
const errors = [];
let served = 0;
page.on('pageerror', (e) => errors.push(e.stack || e.message));

const image = (i) => ({ id: `im-${i}`, file_name: `кадр-${String(i).padStart(4, '0')}.jpg`, width: 1920, height: 1400,
  task_status: 'annotated', annotations: 1, split: 'train', dataset_id: 'ds', dataset_name: 'Станции', tags: [],
  boxes: [{ id: `b${i}`, class_index: 0, x: 300, y: 300, w: 500, h: 400, name: 'Вагон', color: '#f0bd58', source: 'human' }] });
const images = Array.from({ length: TOTAL }, (_, i) => image(i));

try {
  await mkdir(out, { recursive: true });
  await page.route('**/api/**', (route) => {
    const u = new URL(route.request().url());
    const path = u.pathname;
    if (!path.startsWith('/api/')) return route.continue();
    if (/^\/api\/images\/[^/]+\/thumb$/.test(path)) return route.fulfill({ contentType: 'image/svg+xml',
      body: '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="233"><path fill="#647080" d="M0 0H320V233H0Z"/></svg>' });
    if (path === '/api/projects/test/images') {
      const offset = Number(u.searchParams.get('offset') || 0);
      const limit = Number(u.searchParams.get('limit') || 60);
      served = Math.max(served, Math.min(TOTAL, offset + limit));
      return route.fulfill({ json: { datasets: [], splits: {}, total: TOTAL, matched: TOTAL, summary: null, my_role: 'admin',
        images: images.slice(offset, offset + limit) } });
    }
    return route.fulfill({ json: {} });
  });
  await page.route('**/frame-group-test*', (route) => route.fulfill({ contentType: 'text/html', body: `
    <html lang="ru"><meta charset="utf-8"><div id="root"></div><script type="module">
    import RefreshRuntime from '/@react-refresh'; RefreshRuntime.injectIntoGlobalHook(window);
    window.$RefreshReg$ = () => {}; window.$RefreshSig$ = () => (type) => type; window.__vite_plugin_react_preamble_installed__ = true;
    const { default: React } = await import('/node_modules/.vite/deps/react.js');
    const { default: ReactDOM } = await import('/node_modules/.vite/deps/react-dom_client.js');
    const { FrameGroup } = await import('/src/components/mag/frames/FrameGroup.tsx');
    for (const file of ['common','tokens','ui','layout','editor']) await import('/src/styles/' + file + '.css');
    const h = React.createElement;
    const def = { key: 'ds', title: 'Станции', icon: 'images', matched: ${TOTAL}, query: {} };
    const base = {};
    const ov = { boxes: true, labels: false, state: true, split: true };
    const noop = () => {};
    function Fixture() {
      const [collapsed, setCollapsed] = React.useState(false);
      return h('div', { className: 'page', style: { maxWidth: 1000 } }, h(FrameGroup, { def, code: 'test', base, filterKey: 'f', ov, tile: 180,
        collapsed, onCollapse: setCollapsed, tags: [], onTagCreated: noop, onEdited: noop, onError: noop }));
    }
    ReactDOM.createRoot(document.getElementById('root')).render(h(Fixture));
    </script></html>` }));

  await page.goto(base + '/frame-group-test');
  const group = page.locator('.fr-g');
  await expect(group.locator('.fr-tile:not(.fr-more)').first()).toBeVisible();
  await expect(group.locator('.fr-gt')).toContainText('500 кадров');
  await shot('1-first.png');

  // «Показать ещё» в конце окна
  await group.locator('.fr-grid-box').evaluate((el) => el.scrollIntoView({ block: 'end' }));
  await expect(group.locator('.fr-more')).toContainText('+440');
  await group.locator('.fr-more').click();
  await expect.poll(() => served).toBe(260);
  await expect(group.locator('.fr-gh')).not.toContainText('загружаю');

  // «Показать все» из меню группы
  await group.getByRole('button', { name: 'Действия с группой' }).click();
  await page.locator('.ui-opt', { hasText: 'Показать все' }).click();
  await expect.poll(() => served).toBe(TOTAL);
  await expect(group.locator('.fr-gh')).not.toContainText('загружаю');
  await expect(group.locator('.fr-more')).toHaveCount(0);

  // Конец на месте, начала в DOM нет: окно, а не все 500
  await group.locator('.fr-grid-box').evaluate((el) => el.scrollIntoView({ block: 'end' }));
  await expect(group.locator('.fr-name', { hasText: /^кадр-0499$/ })).toBeVisible();
  await expect(group.locator('.fr-name', { hasText: /^кадр-0000$/ })).toHaveCount(0);
  const dom = await group.locator('.fr-tile').count();
  expect(dom).toBeLessThan(120);
  await shot('2-end.png');

  // Обратно наверх — начало вернулось
  await group.locator('.fr-grid-box').evaluate((el) => el.scrollIntoView({ block: 'start' }));
  await expect(group.locator('.fr-name', { hasText: /^кадр-0000$/ })).toBeVisible();

  expect(errors, errors.join('\n')).toEqual([]);
  console.log(`frame-group-window: ok (плиток в DOM на конце: ${dom})`);
} catch (e) {
  if (errors.length) console.log('Ошибки страницы:\n' + errors.join('\n---\n'));
  await shot('fail.png').catch(() => {});
  throw e;
} finally {
  await browser.close();
}
