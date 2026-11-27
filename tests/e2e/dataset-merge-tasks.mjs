// Настоящий TransferDialog: слияние датасета незакрытых тасок — предупреждение и подтверждение. API подменён.
import { chromium, expect } from '@playwright/test';
import { mkdir } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';

const browser = await chromium.launch({ channel: 'chrome' });
const page = await browser.newPage({ viewport: { width: 1200, height: 800 } });
const base = process.env.BASE || 'http://127.0.0.1:5181';
const out = new URL('./test-results/dataset-merge-tasks/', import.meta.url);
const shot = (name) => page.screenshot({ path: fileURLToPath(new URL(name, out)) });
const errors = [];
const merges = [];
page.on('pageerror', (e) => errors.push(e.stack || e.message));
try {
  await mkdir(out, { recursive: true });
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith('/api/')) return route.continue();
    if (path.endsWith('/datasets/src/usage')) return route.fulfill({ json: { id: 'src', name: 'Станции осень', images: 1240, annotations: 5100,
      tasks: [{ id: 't1', name: 'Станции, партия 3', status: 'in_progress', target: true },
              { id: 't2', name: 'Проверка вагонов', status: 'updating', target: false }], unbuilt_sets: [] } });
    if (path.endsWith('/datasets/src/merge')) {
      merges.push(route.request().postDataJSON());
      return route.fulfill({ json: { moved: 1240, target_id: 'dst', tasks: 2 } });
    }
    return route.fulfill({ json: {} });
  });
  await page.route('**/dataset-merge-test*', (route) => route.fulfill({ contentType: 'text/html', body: `
    <html lang="ru"><meta charset="utf-8"><div id="root"></div><script type="module">
    import RefreshRuntime from '/@react-refresh'; RefreshRuntime.injectIntoGlobalHook(window);
    window.$RefreshReg$ = () => {}; window.$RefreshSig$ = () => (type) => type; window.__vite_plugin_react_preamble_installed__ = true;
    const { default: React } = await import('/node_modules/.vite/deps/react.js');
    const { default: ReactDOM } = await import('/node_modules/.vite/deps/react-dom_client.js');
    const { TransferDialog } = await import('/src/components/mag/frames/TransferDialog.tsx');
    for (const file of ['common','tokens','ui','layout']) await import('/src/styles/' + file + '.css');
    const h = React.createElement;
    const datasets = [{ id: 'src', name: 'Станции осень' }, { id: 'dst', name: 'Станции' }];
    ReactDOM.createRoot(document.getElementById('root')).render(h(TransferDialog, { code: 'test',
      source: datasets[0], datasets, ids: null, onClose: () => {}, onDone: (moved) => { window.testDone = moved; } }));
    </script></html>` }));

  await page.goto(base + '/dataset-merge-test');
  const dialog = page.getByRole('dialog');
  const warning = dialog.locator('.ui-notice.warn');
  await expect(warning).toContainText('Датасет используют незакрытые таски');
  await expect(warning).toContainText('«Станции, партия 3» будет сдавать новые кадры в выбранный датасет');
  await expect(warning).toContainText('«Проверка вагонов» — правит кадры этого датасета');
  await expect(warning).toContainText('Отменить слияние нельзя');
  const button = dialog.getByRole('button', { name: 'Слить датасеты' });

  await dialog.getByRole('combobox', { name: 'Датасет назначения' }).click();
  await page.getByRole('option', { name: 'Станции', exact: true }).click();
  await expect(warning).toContainText('будет сдавать новые кадры в «Станции»');
  // Без подтверждения слить нельзя
  await expect(button).toBeDisabled();
  await shot('1-warning.png');
  await warning.getByRole('checkbox', { name: /Понимаю, что таски переключатся на «Станции»/ }).check();
  await expect(button).toBeEnabled();
  await button.click();
  await expect.poll(() => page.evaluate(() => window.testDone)).toBe(1240);
  expect(merges).toEqual([{ target_dataset_id: 'dst' }]);
  expect(errors, errors.join('\n')).toEqual([]);
  console.log('dataset-merge-tasks: ok');
} catch (e) {
  if (errors.length) console.log('Ошибки страницы:\n' + errors.join('\n---\n'));
  await shot('fail.png').catch(() => {});
  throw e;
} finally {
  await browser.close();
}
