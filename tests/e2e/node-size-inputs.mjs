// Инспектор узла: ширина и высота в пикселях — ползунок (пределы) и поле ввода (точное число).
// Настоящий NodeInspector с узлами «Умный кроп» и «Слияние сеткой», каталог подменён.
// Запуск: Vite на BASE (задача cut-gallery-dev), затем node tests/e2e/node-size-inputs.mjs.
import { chromium, expect } from "@playwright/test";
import { mkdir, unlink, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";

const base = process.env.BASE || "http://127.0.0.1:5181";
const harness = new URL(`../../frontend/.node-size-check-${process.pid}.tsx`, import.meta.url);
const harnessUrl = `/${harness.pathname.split("/").at(-1)}`;
const out = new URL("../../.most/tmp/node-size-inputs/", import.meta.url);

const num = (key, label, low, high, def, extra = {}) => ({ key, label, kind: "number", low, high, default: def, ...extra });
const catalogue = {
  available: true,
  groups: [{ key: "geometry", title: "Геометрия" }],
  nodes: [{
    op: "SmartCrop", name: "Умный кроп по объектам", group: "geometry", group_title: "Геометрия",
    why: "Режет кадр на окна.", available: true, reason: null, fanout: true,
    chance: num("chance", "Как часто", 0, 1, 0.5, { step: 0.05 }),
    params: [
      num("width", "Ширина, px", 64, 4096, 640, { int: true, field: "input" }),
      num("height", "Высота, px", 64, 4096, 640, { int: true, field: "input" }),
      num("min_visibility", "Порог видимости", 0.05, 1, 0.5, { step: 0.05 }),
      num("min_side", "Срез не тоньше, px", 0, 256, 8, { int: true }),
    ],
  }],
};
const errors = [];

const browser = await chromium.launch({ channel: "chrome", args: ["--disable-features=LocalNetworkAccessChecks,LocalNetworkAccessChecksWebSockets"] });
const page = await browser.newPage({ viewport: { width: 420, height: 900 } });
page.on("pageerror", (e) => errors.push(e.message));
page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });

try {
  await mkdir(out, { recursive: true });
  await writeFile(harness, `
    import React, {useState} from 'react';
    import {createRoot} from 'react-dom/client';
    import NodeInspector from './src/components/aug/NodeInspector';
    import './src/styles/common.css'; import './src/styles/tokens.css'; import './src/styles/ui.css';
    import './src/styles/graphed.css';
    import '@fontsource/onest/400.css'; import '@fontsource/onest/500.css'; import '@fontsource/onest/600.css';
    const kind = new URLSearchParams(location.search).get('kind') || 'aug';
    const start = kind === 'mosaic'
      ? {label: 'Слияние сеткой', rows: 2, cols: 2, width: 1280, height: 1280}
      : {op: 'SmartCrop', label: 'Умный кроп', chance: 1, args: {width: 640, height: 640, min_visibility: 0.5, min_side: 8}};
    function App() {
      const [params, setParams] = useState(start);
      window.params = params;
      const node = {id: 'n', position: {x: 0, y: 0}, data: {kind, params}};
      return <div className="ge-drawer" style={{width: 400}}>
        <NodeInspector node={node} catalogue={${JSON.stringify(catalogue)}} totals={null}
          onChange={(next) => setParams((p) => ({...p, ...next}))} onRemove={() => {}} pinned={false} onPin={() => {}} />
      </div>;
    }
    createRoot(document.getElementById('root')).render(<App />);
  `);
  await page.route("**/node-size-check*", (route) => route.fulfill({ contentType: "text/html", body: `<meta charset="utf-8"><link rel="icon" href="data:,"><div id="root"></div>
    <script type="module">import RefreshRuntime from '/@react-refresh'; RefreshRuntime.injectIntoGlobalHook(window);
    window.$RefreshReg$=()=>{}; window.$RefreshSig$=()=>type=>type; window.__vite_plugin_react_preamble_installed__=true;</script>
    <script type="module" src="${harnessUrl}"></script>` }));
  const arg = (key) => page.evaluate((k) => (window.params.args ?? window.params)[k], key);

  // --- Умный кроп ---
  await page.goto(`${base}/node-size-check`);
  const width = page.getByLabel("Ширина, px, число", { exact: true });
  const height = page.getByLabel("Высота, px, число", { exact: true });
  await expect(width).toHaveValue("640");
  await expect(height).toHaveValue("640");
  expect(await page.getByLabel("Ширина, px", { exact: true }).getAttribute("type")).toBe("range");   // ползунок остался
  expect(await page.getByLabel("Порог видимости").getAttribute("type")).toBe("range");
  expect(await page.getByLabel("Срез не тоньше, px").getAttribute("type")).toBe("range");
  await page.screenshot({ path: fileURLToPath(new URL("smart-crop.png", out)), fullPage: true });

  await width.fill("12");                                   // по пути к 1280 — ничего не уходит
  expect(await arg("width")).toBe(640);
  await width.fill("1280");
  await width.press("Enter");
  expect(await arg("width")).toBe(1280);
  await expect(width).toHaveValue("1280");

  await height.fill("99999");
  await height.press("Tab");                                // уход с поля — тоже ввод
  expect(await arg("height")).toBe(4096);
  await expect(height).toHaveValue("4096");

  await height.fill("abc");
  await height.press("Enter");
  expect(await arg("height")).toBe(4096);
  await expect(height).toHaveValue("4096");

  await width.fill("50");
  await width.press("Enter");
  expect(await arg("width")).toBe(64);

  await width.fill("700");
  await width.press("Escape");
  await expect(width).toHaveValue("64");
  expect(await arg("width")).toBe(64);

  await width.fill("1 920,4");                              // пробел и запятая — как пишет человек
  await width.press("Enter");
  expect(await arg("width")).toBe(1920);
  expect(await arg("min_visibility")).toBe(0.5);           // соседние параметры не тронуты

  // --- Слияние сеткой ---
  await page.goto(`${base}/node-size-check?kind=mosaic`);
  const gw = page.getByLabel("Ширина кадра, px, число", { exact: true });
  await expect(gw).toHaveValue("1280");
  expect(await page.getByLabel("Ширина кадра, px", { exact: true }).getAttribute("type")).toBe("range");
  expect(await page.getByLabel("Строк", { exact: true }).getAttribute("type")).toBe("range");
  await gw.fill("960");
  await gw.press("Enter");
  expect(await arg("width")).toBe(960);
  await page.screenshot({ path: fileURLToPath(new URL("mosaic.png", out)), fullPage: true });

  if (errors.length) throw new Error("Ошибки страницы: " + errors.join(" | "));
  console.log("PASS node-size-inputs");
} finally {
  await browser.close();
  await unlink(harness).catch(() => {});
}
