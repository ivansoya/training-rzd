// Режим рамки: настоящий BoxCanvas на тестовой странице и настоящий AnnotationEditor с подменённым API.
// Чужие объекты в режиме рамки мышь не замечает, выбранный бокс двигают и тянут за углы и стороны
// целиком (середин нет), режим после постановки не сбрасывается, Shift + протяжка — панорама, колесо — зум.
import { chromium, expect } from '@playwright/test';

const base = process.env.BASE || 'http://127.0.0.1:5181';
const browser = await chromium.launch({ channel: 'chrome' });
const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
const errors = [];
page.on('pageerror', (e) => errors.push(e.stack || e.message));
const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="500"><path fill="#647080" d="M0 0H800V500H0Z"/></svg>';
const round = (b) => b && { x: Math.round(b.x), y: Math.round(b.y), w: Math.round(b.w), h: Math.round(b.h) };

async function frameReady() {
  await page.waitForFunction(() => document.querySelector('.mag-cv-frame img')?.naturalWidth > 0);
  await expect(page.locator('.mag-cv')).toHaveAttribute('aria-busy', 'false');
  await expect.poll(() => page.locator('.mag-cv-frame').evaluate((e) => e.getBoundingClientRect().width)).toBeGreaterThan(500);
}
const at = async (x, y) => {
  const f = await page.locator('.mag-cv-frame').boundingBox();
  return { x: f.x + x / 800 * f.width, y: f.y + y / 500 * f.height };
};
async function drag(from, to, mods = []) {
  const a = await at(...from), b = await at(...to);
  for (const m of mods) await page.keyboard.down(m);
  await page.mouse.move(a.x, a.y);
  await page.mouse.down();
  await page.mouse.move((a.x + b.x) / 2, (a.y + b.y) / 2, { steps: 3 });
  await page.mouse.move(b.x, b.y, { steps: 3 });
  await page.mouse.up();
  for (const m of [...mods].reverse()) await page.keyboard.up(m);
}
async function click(x, y) { const p = await at(x, y); await page.mouse.click(p.x, p.y); }
const transform = () => page.locator('.mag-cv-canvas').evaluate((e) => e.style.transform);

try {
  // ---------- 1. Холст ----------
  await page.route('**/box-tool-canvas', (route) => route.fulfill({ contentType: 'text/html', body: `
    <html lang="ru"><meta charset="utf-8"><div id="root"></div><script type="module">
    import RefreshRuntime from '/@react-refresh'; RefreshRuntime.injectIntoGlobalHook(window);
    window.$RefreshReg$ = () => {}; window.$RefreshSig$ = () => (type) => type; window.__vite_plugin_react_preamble_installed__ = true;
    const { default: React } = await import('/node_modules/.vite/deps/react.js');
    const { default: ReactDOM } = await import('/node_modules/.vite/deps/react-dom_client.js');
    const { default: BoxCanvas } = await import('/src/components/mag/BoxCanvas.tsx');
    await import('/src/styles/editor.css');
    const h = React.createElement;
    function Fixture() {
      const [boxes, setBoxes] = React.useState([]), [tool, setTool] = React.useState('box'), [selected, setSelected] = React.useState(null);
      const ref = React.useRef(null);
      window.fixture = { boxes, selected, setBoxes, setTool, setSelected, ref };
      return h('div', { style: { display: 'flex', height: 800 } }, h(BoxCanvas, {
        ref, imageId: 'test', src: 'data:image/svg+xml,' + encodeURIComponent(${JSON.stringify(svg)}),
        width: 800, height: 500, boxes, tool, selected, editable: true, activeClass: 0,
        labelOf: () => ({ name: 'Вагон', color: '#f0bd58' }),
        onSelect: (i) => setSelected(i), onBoxes: setBoxes,
      }));
    }
    ReactDOM.createRoot(document.getElementById('root')).render(h(Fixture));
    </script></html>` }));
  await page.goto(`${base}/box-tool-canvas`);
  await frameReady();
  const state = () => page.evaluate(() => ({ boxes: window.fixture.boxes, selected: window.fixture.selected }));
  const reset = async (tool = 'box', sel = 1) => {
    await page.evaluate(([tool, sel]) => {
      const f = window.fixture;
      f.ref.current.fit(); f.setTool(tool); f.setSelected(sel);
      f.setBoxes([{ class_index: 0, x: 100, y: 100, w: 200, h: 150 }, { class_index: 0, x: 450, y: 200, w: 250, h: 200 }]);
    }, [tool, sel]);
    // Ждём сам сброс: число фигур до и после бывает одинаковым
    await page.waitForFunction(([tool, sel]) => {
      const f = window.fixture;
      return f.selected === sel && f.boxes.length === 2 && !f.boxes[0].kind && f.boxes[1].w === 250 &&
        document.querySelector('.mag-cv').classList.contains(tool === 'box' ? 'cur-box' : 'cur-pick');
    }, [tool, sel]);
  };

  // Якоря: четыре угла и четыре стороны, середин нет; курсоры по направлению
  await reset();
  await expect(page.locator('.mag-cv-h')).toHaveCount(4);
  await expect(page.locator('.mag-cv-side')).toHaveCount(4);
  const cursor = (sel) => page.locator(sel).evaluate((e) => getComputedStyle(e).cursor);
  expect(await cursor('.mag-cv-side.t')).toBe('ns-resize');
  expect(await cursor('.mag-cv-side.l')).toBe('ew-resize');
  expect(await cursor('.mag-cv-h.tl')).toBe('nwse-resize');
  expect(await cursor('.mag-cv-h.tr')).toBe('nesw-resize');
  expect(await cursor('.mag-cv')).toBe('crosshair');
  console.log('ok: 4 угла + 4 стороны, курсоры ns/ew/nwse/nesw');

  // Сторона тянется целиком: меняется только своя грань
  await drag([575, 200], [575, 170]);
  expect(round((await state()).boxes[1])).toEqual({ x: 450, y: 170, w: 250, h: 230 });
  await drag([700, 300], [730, 300]);
  expect(round((await state()).boxes[1])).toEqual({ x: 450, y: 170, w: 280, h: 230 });
  // Угол — поверх сторон: в точке угла тянутся обе грани
  await drag([450, 170], [430, 150]);
  expect(round((await state()).boxes[1])).toEqual({ x: 430, y: 150, w: 300, h: 250 });
  console.log('ok: сторона тянет одну грань, угол — обе');

  // Внутри выбранного — перенос, новый не рисуется
  await drag([580, 280], [600, 300]);
  let s = await state();
  expect(s.boxes.length).toBe(2);
  expect(round(s.boxes[1])).toEqual({ x: 450, y: 170, w: 300, h: 250 });
  expect(s.selected).toBe(1);
  console.log('ok: протяжка внутри выбранного двигает его');

  // По чужому боксу — новый бокс, чужой не выбирается и не меняется
  await drag([150, 150], [250, 220]);
  s = await state();
  expect(s.boxes.length).toBe(3);
  expect(round(s.boxes[0])).toEqual({ x: 100, y: 100, w: 200, h: 150 });
  expect(round(s.boxes[2])).toEqual({ x: 150, y: 150, w: 100, h: 70 });
  expect(s.selected).toBe(2);
  // Поставленный остаётся выбранным, его стороны работают
  await expect(page.locator('.mag-cv-side')).toHaveCount(4);
  console.log('ok: протяжка по чужому боксу рисует новый, он выбран');

  // Щелчок вне выбранного (в том числе по чужому боксу) снимает выбор и ничего не добавляет
  await click(120, 120);
  s = await state();
  expect(s.selected).toBe(null);
  expect(s.boxes.length).toBe(3);
  await expect(page.locator('.mag-cv-h')).toHaveCount(0);
  console.log('ok: щелчок по чужому снимает выбор, без нового бокса');

  // Протяжка вне выбранного: выбор снимается и сразу рисуется новый
  await reset();
  await drag([20, 20], [80, 70]);
  s = await state();
  expect(s.boxes.length).toBe(3);
  expect(s.selected).toBe(2);
  console.log('ok: протяжка снаружи рисует новый бокс сразу');

  // Shift + протяжка — панорама, бокс не рисуется; колесо — зум
  await reset();
  const before = await transform();
  await drag([150, 150], [250, 250], ['Shift']);
  expect((await state()).boxes.length).toBe(2);
  expect(await transform()).not.toBe(before);
  const zoomBefore = await transform();
  const c = await at(400, 250);
  await page.mouse.move(c.x, c.y);
  await page.mouse.wheel(0, -200);
  await expect.poll(transform).not.toBe(zoomBefore);
  console.log('ok: Shift + протяжка двигает кадр, колесо зумит, бокс не рисуется');

  // Мелкий бокс: стороны тянутся и без зума (полоса уже), за середину он переносится
  await page.evaluate(() => { const f = window.fixture; f.ref.current.fit(); f.setBoxes([{ class_index: 0, x: 400, y: 250, w: 12, h: 10 }]); f.setSelected(0); });
  await expect(page.locator('.mag-cv-h')).toHaveCount(4);
  await expect(page.locator('.mag-cv-side')).toHaveCount(4);
  const band = await page.locator('.mag-cv-side.t').evaluate((e) => Number(e.getAttribute('height')));
  expect(band).toBeGreaterThanOrEqual(4);
  expect(band).toBeLessThan(10);
  await drag([406, 250], [406, 244]);
  expect(round((await state()).boxes[0])).toEqual({ x: 400, y: 244, w: 12, h: 16 });
  await drag([412, 252], [418, 252]);
  expect(round((await state()).boxes[0])).toEqual({ x: 400, y: 244, w: 18, h: 16 });
  await drag([409, 252], [415, 258]);
  expect(round((await state()).boxes[0])).toEqual({ x: 406, y: 250, w: 18, h: 16 });
  console.log(`ok: у мелкого бокса стороны тянутся без зума (полоса ${band.toFixed(1)} px), середина переносит`);

  // Контур в режиме рамки тоже прозрачен: по нему рисуется бокс
  await page.evaluate(() => {
    const f = window.fixture; f.ref.current.fit(); f.setSelected(0);
    f.setBoxes([{ class_index: 0, kind: 'polygon', x: 100, y: 100, w: 300, h: 200, parts: [[[100, 100], [400, 100], [400, 300], [100, 300]]] }]);
  });
  await drag([200, 200], [300, 260]);
  s = await state();
  expect(s.boxes.length).toBe(2);
  expect(s.selected).toBe(1);
  console.log('ok: выбранный контур в режиме рамки не мешает рисовать');

  // Выбор (V) — по-старому: щелчок выбирает объект
  await reset('select', null);
  await click(150, 150);
  expect((await state()).selected).toBe(0);
  await expect(page.locator('.mag-cv-side')).toHaveCount(4);
  console.log('ok: в выборе щелчок выбирает объект, стороны тянутся');

  // ---------- 2. Редактор кадров: режим рамки не сбрасывается ----------
  const project = { id: 'project', code: 'test', name: 'Режим рамки', status: 'ready', created_at: '2026-11-30T09:00:00Z' };
  const puts = [];
  let srv = 0;
  await page.route('**/api/**', (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (!path.startsWith('/api/')) return route.continue();
    if (/\/(file|thumb|preview)$/.test(path)) return route.fulfill({ contentType: 'image/svg+xml', body: svg });
    if (path === '/api/auth/me') return route.fulfill({ json: { user: { id: 'me', display_name: 'Проверка' }, projects: [{ ...project, role: 'admin', role_label: 'Админ' }] } });
    if (path === '/api/projects/test/classes') return route.fulfill({ json: { classes: [
      { id: 'wagon', class_index: 0, name: 'Вагон', color: '#f0bd58', superclass_id: null, superclass_name: null, annotations: 0 },
    ], superclasses: [], can_edit: true, can_manage: true } });
    if (/^\/api\/images\/image-0\/annotations$/.test(path) && req.method() === 'PUT') {
      const body = req.postDataJSON();
      puts.push(body.boxes);
      return route.fulfill({ json: { saved: body.boxes.length, clamped: 0, task_status: 'annotated', rev: ++srv,
        shapes: body.boxes.map((b, i) => ({ id: b.id ?? `srv-${srv}-${i}`, source: b.source ?? 'human', pending: false })) } });
    }
    if (path.endsWith('/stream')) return route.fulfill({ contentType: 'text/event-stream', body: ': test\n\n' });
    return route.fulfill({ json: { classes: [], boxes: [], agents: [], mappings: {}, runs: [], questions: [], events: [], rev: null } });
  });
  await page.route('**/box-tool-editor', (route) => route.fulfill({ contentType: 'text/html', body: `
    <html lang="ru"><meta charset="utf-8"><div id="root"></div><script type="module">
    import RefreshRuntime from '/@react-refresh'; RefreshRuntime.injectIntoGlobalHook(window);
    window.$RefreshReg$ = () => {}; window.$RefreshSig$ = () => (type) => type; window.__vite_plugin_react_preamble_installed__ = true;
    const { default: React } = await import('/node_modules/.vite/deps/react.js');
    const { default: ReactDOM } = await import('/node_modules/.vite/deps/react-dom_client.js');
    const { BrowserRouter } = await import('/node_modules/.vite/deps/react-router-dom.js');
    const { default: AuthGate } = await import('/src/components/auth/AuthGate.tsx');
    const { default: Editor } = await import('/src/components/mag/AnnotationEditor.tsx');
    for (const file of ['common','editor','video','tokens','ui','layout','editor-ui']) await import('/src/styles/' + file + '.css');
    const h = React.createElement, noop = () => {};
    const start = [{ id: 'image-0', task_status: 'annotated', file_name: 'Кадр', width: 800, height: 500, rev: 1, annotations: 1, tag_ids: [],
      boxes: [{ id: 'a', class_index: 0, x: 100, y: 100, w: 200, h: 150, source: 'human', name: 'Вагон', color: '#f0bd58' }] }];
    function Fixture() {
      const [images, setImages] = React.useState(start);
      window.testState = { images };
      return h(Editor, { code: 'test', scope: { kind: 'task', taskId: 'test', taskName: 'Рамка' }, images, index: 0,
        readOnly: false, tags: [], people: [], canTag: false, onIndex: noop, onClose: noop,
        onChanged: (id, patch) => setImages((list) => list.map((im) => (im.id === id ? { ...im, ...patch } : im))),
        onTags: noop, onTagCreated: noop });
    }
    ReactDOM.createRoot(document.getElementById('root')).render(h(BrowserRouter, null, h(AuthGate, null, h(Fixture))));
    </script></html>` }));
  await page.goto(`${base}/box-tool-editor`);
  await frameReady();
  const boxTool = page.getByRole('button', { name: 'Рамка', exact: true });
  const shapes = () => page.locator('.mag-cv-sh:not(.mag-cv-ov)').count();
  await page.keyboard.press('b');
  await expect(boxTool).toHaveAttribute('aria-pressed', 'true');
  await drag([450, 250], [650, 400]);
  await expect.poll(shapes).toBe(2);
  await expect(boxTool).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('.mag-cv-sh.on:not(.mag-cv-ov)')).toHaveCount(1);
  // Второй подряд — поверх первого бокса, без переключений
  await drag([150, 150], [260, 230]);
  await expect.poll(shapes).toBe(3);
  await expect(boxTool).toHaveAttribute('aria-pressed', 'true');
  console.log('ok: редактор остаётся в режиме рамки, боксы рисуются подряд, в т. ч. поверх чужого');

  // Щелчок снаружи снимает выбор и не оставляет пустого шага: Ctrl+Z сразу снимает последний бокс
  await click(30, 470);
  await expect(page.locator('.mag-cv-sh.on:not(.mag-cv-ov)')).toHaveCount(0);
  expect(await shapes()).toBe(3);
  await page.keyboard.press('Control+z');
  await expect.poll(shapes).toBe(2);
  console.log('ok: щелчок снаружи снимает выбор без пустого шага отмены');

  // V — выход в выбор
  await page.keyboard.press('v');
  await expect(page.getByRole('button', { name: 'Выбор', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await expect.poll(() => puts.length).toBeGreaterThan(0);
  expect(errors).toEqual([]);
  console.log('PASS: box tool');
} finally {
  await browser.close();
}
