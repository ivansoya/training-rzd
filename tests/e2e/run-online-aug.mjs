// Окно запуска обучения: режим аугментаций на лету (YOLO / онлайн-граф / ничего).
// Настоящий RunDialog против подменённого API. Запуск: Vite на BASE (задача cut-gallery-dev).
import { chromium, expect } from "@playwright/test";
import { mkdir, unlink, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";

const base = process.env.BASE || "http://127.0.0.1:5181";
const harness = new URL(`../../frontend/.run-online-check-${process.pid}.tsx`, import.meta.url);
const harnessUrl = `/${harness.pathname.split("/").at(-1)}`;
const out = new URL("../../.most/tmp/online-aug/shots/", import.meta.url);

const spec = (type, def, extra = {}) => ({ type, default: def, group: "main", ...extra });
const params = {
  epochs: spec("int", 100, { min: 1, max: 1000 }), imgsz: spec("int", 640, { min: 64, max: 2048, step: 32 }),
  batch: spec("int", 16, { min: 1, max: 128 }), patience: spec("int", 30, { min: 0, max: 1000 }),
  augment_mode: spec("str", "yolo", { group: "aug", choices: ["yolo", "online", "off", "graph"] }),
  aug_graph: spec("str", null, { group: "aug" }),
  graph_close_mosaic: spec("int", 10, { group: "aug", min: 0, max: 1000 }),
  mosaic: spec("float", 1.0, { group: "aug", min: 0, max: 1 }), fliplr: spec("float", 0.5, { group: "aug", min: 0, max: 1 }),
};
const augDefaults = { mosaic: 1.0, fliplr: 0.5 };
const one = [{ id: "src", name: "Источник" }];
const graphs = [
  { id: "g1", name: "Искра · онлайн YOLO", version: 2, version_id: "v1", stats: { sources: one, multiplier: 1, nodes: 5 } },
  { id: "g2", name: "Два источника", version: 1, version_id: "v2", stats: { sources: [...one, { id: "s2", name: "Ночь" }] } },
];
const sets = [{ id: "set-copies", name: "Искра ×2", kind: "polygon", status: "ready",
  counts: { samples: 2491, train: 2132, val: 359 }, graph: { id: "g0", name: "Искра · ×2", version: 1, version_id: "v0" } }];
const errors = [], posted = [];

const browser = await chromium.launch({ channel: "chrome", args: ["--disable-features=LocalNetworkAccessChecks,LocalNetworkAccessChecksWebSockets"] });
const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
page.on("pageerror", (e) => errors.push(e.message));
page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
const settle = () => page.evaluate(async () => { await document.fonts.ready; });

try {
  await mkdir(out, { recursive: true });
  await writeFile(harness, `
    import React from 'react';
    import {createRoot} from 'react-dom/client';
    import {BrowserRouter} from 'react-router-dom';
    import RunDialog from './src/components/mag/runs/RunDialog';
    import './src/styles/common.css'; import './src/styles/tokens.css'; import './src/styles/ui.css';
    import './src/styles/layout.css';
    import '@fontsource/onest/400.css'; import '@fontsource/onest/500.css'; import '@fontsource/onest/600.css';
    const seed = JSON.parse(new URLSearchParams(location.search).get('seed') || '{}');
    createRoot(document.getElementById('root')).render(<BrowserRouter>
      <RunDialog code="ISKRA" seed={seed} onClose={()=>{}} onStarted={(r)=>{window.started=r}} />
    </BrowserRouter>);
  `);
  await page.route("**/run-online-check*", (route) => route.fulfill({ contentType: "text/html", body: `<meta charset="utf-8"><link rel="icon" href="data:,"><div id="root"></div>
    <script type="module">import RefreshRuntime from '/@react-refresh'; RefreshRuntime.injectIntoGlobalHook(window);
    window.$RefreshReg$=()=>{}; window.$RefreshSig$=()=>type=>type; window.__vite_plugin_react_preamble_installed__=true;</script>
    <script type="module" src="${harnessUrl}"></script>` }));
  await page.route("**/api/**", (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (!path.startsWith("/api/")) return route.continue();
    if (path === "/api/projects/ISKRA/trainsets") return route.fulfill({ json: { sets, role: "admin" } });
    if (path === "/api/models") return route.fulfill({ json: { available: true, params, aug_defaults: augDefaults,
      models: [{ id: "yolo26s-seg", name: "YOLO26s-seg", task: "segment", size: "лёгкая", note: "", builtin: true, cached: true }] } });
    if (path === "/api/projects/ISKRA/aug") return route.fulfill({ json: { graphs, mine: [], role: "admin" } });
    if (path === "/api/gpu") return route.fulfill({ json: { cards: [], devices: [] } });
    if (path === "/api/projects/ISKRA/runs" && route.request().method() === "POST") {
      posted.push(route.request().postDataJSON());
      return route.fulfill({ status: 202, json: { id: "run", number: 3 } });
    }
    return route.fulfill({ status: 404, json: { error: "Unexpected API " + path } });
  });

  // 1. Набор с копиями графа: по умолчанию YOLO, подсказка о копиях, ручки YOLO видны.
  await page.goto(base + "/run-online-check");
  const dialog = page.getByRole("dialog");
  const modes = dialog.getByRole("radiogroup", { name: "Аугментации на лету" });
  await expect(modes.getByRole("radio", { name: /Встроенные YOLO/ })).toBeChecked();
  await expect(dialog.getByText("В наборе уже лежат копии из графа «Искра · ×2» v1")).toBeVisible();
  // Ручки YOLO свёрнуты в строку «рекомендуемые» и раскрываются по щелчку
  await expect(dialog.getByText("Мозаика, p")).toHaveCount(0);
  await dialog.getByRole("button", { name: /Ручки YOLO/ }).click();
  await expect(dialog.getByText("Мозаика, p")).toBeVisible();
  await settle();
  await page.screenshot({ path: fileURLToPath(new URL("1-yolo.png", out)) });

  // 2. Онлайн: ручек YOLO нет, граф не выбран — запуск недоступен; граф с двумя источниками не предлагается.
  await modes.getByRole("radio", { name: /Онлайн-граф/ }).check();
  await expect(dialog.getByText("Мозаика, p")).toHaveCount(0);
  const run = dialog.getByRole("button", { name: "Запустить" });
  await expect(run).toBeDisabled();
  await dialog.getByRole("combobox", { name: "Граф" }).click();
  await expect(page.getByRole("option", { name: /Искра · онлайн YOLO/ })).toBeVisible();
  await expect(page.getByRole("option", { name: /Два источника/ })).toHaveCount(0);
  await page.getByRole("option", { name: /Искра · онлайн YOLO/ }).click();
  await expect(dialog.getByText("Без мозаики в конце, эпох")).toBeVisible();
  await expect(run).toBeEnabled();
  await settle();
  await page.screenshot({ path: fileURLToPath(new URL("2-online.png", out)) });
  await run.click();
  await expect.poll(() => posted.length).toBe(1);
  const sent = posted[0].params;
  if (sent.augment_mode !== "online" || sent.aug_graph !== "v1" || sent.graph_close_mosaic !== 10) {
    throw new Error("Неверные параметры онлайн-запуска: " + JSON.stringify(sent));
  }
  if ("mosaic" in sent || "fliplr" in sent) throw new Error("Ручки YOLO ушли в онлайн-запуск: " + JSON.stringify(sent));

  // 3. Повтор прежнего обучения на наборе с графом («graph») — это «Без аугментаций», без ручек и графа.
  const seed = encodeURIComponent(JSON.stringify({ setId: "set-copies", params: { augment_mode: "graph", mosaic: 1 } }));
  await page.goto(`${base}/run-online-check?seed=${seed}`);
  const again = page.getByRole("dialog").getByRole("radiogroup", { name: "Аугментации на лету" });
  await expect(again.getByRole("radio", { name: /Без аугментаций/ })).toBeChecked();
  await page.getByRole("dialog").getByRole("button", { name: "Запустить" }).click();
  await expect.poll(() => posted.length).toBe(2);
  if (posted[1].params.augment_mode !== "off" || "mosaic" in posted[1].params || "aug_graph" in posted[1].params) {
    throw new Error("Неверный повтор: " + JSON.stringify(posted[1].params));
  }

  // 4. Узкий экран: окно в пределах ширины, переключатель не вылезает.
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(base + "/run-online-check");
  await page.getByRole("dialog").getByRole("radiogroup", { name: "Аугментации на лету" })
    .getByRole("radio", { name: /Онлайн-граф/ }).check();
  await settle();
  const box = await page.getByRole("dialog").boundingBox();
  if (box.x < 0 || box.x + box.width > 390) throw new Error("Окно шире экрана: " + JSON.stringify(box));
  const seg = await page.getByRole("radiogroup", { name: "Аугментации на лету" }).boundingBox();
  if (seg.x + seg.width > box.x + box.width + 1) throw new Error("Переключатель вылез за окно: " + JSON.stringify(seg));
  await page.screenshot({ path: fileURLToPath(new URL("3-mobile.png", out)) });

  const real = errors.filter((e) => !e.includes("404"));
  if (real.length) throw new Error("Ошибки страницы: " + real.join(" | "));
  console.log("PASS: YOLO по умолчанию на наборе с копиями, онлайн-граф с одним источником, повтор «graph» → без аугментаций, 390 px");
} catch (error) {
  console.error("Ошибки браузера:", errors);
  await page.screenshot({ path: fileURLToPath(new URL("failure.png", out)), fullPage: true });
  throw error;
} finally {
  await browser.close();
  await unlink(harness).catch(() => {});
}
