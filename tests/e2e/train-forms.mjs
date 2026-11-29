// Окно запуска обучения (порог мелких объектов, название наверху) и мастер набора (вид разметки, таги строк).
// Настоящие RunDialog и SetWizard против подменённого API. Запуск: Vite на BASE (задача cut-gallery-dev).
import { chromium, expect } from "@playwright/test";
import { mkdir, unlink, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";

const base = process.env.BASE || "http://127.0.0.1:5181";
const harness = new URL(`../../frontend/.train-forms-check-${process.pid}.tsx`, import.meta.url);
const harnessUrl = `/${harness.pathname.split("/").at(-1)}`;
const out = new URL("../../.most/tmp/train-forms-e2e/shots/", import.meta.url);

const spec = (type, def, extra = {}) => ({ type, default: def, group: "main", ...extra });
const params = {
  epochs: spec("int", 100, { min: 1, max: 1000 }), imgsz: spec("int", 640, { min: 64, max: 2048, step: 32 }),
  batch: spec("int", 16, { min: 1, max: 128 }), patience: spec("int", 30, { min: 0, max: 1000 }),
  augment_mode: spec("str", "yolo", { group: "aug", choices: ["yolo", "online", "off", "graph"] }),
  mosaic: spec("float", 1.0, { group: "aug", min: 0, max: 1 }),
  min_object: spec("int", 16, { group: "data", min: 0, max: 256 }),
  min_object_mode: spec("str", "paint", { group: "data", choices: ["paint", "drop"] }),
  min_object_val: spec("bool", true, { group: "data" }),
};
// Гистограмма как у сервера (dataprep_svc/samples.py): log2-шкала, 13 октав по 16 ступеней
const bin = (share) => Math.min(Math.max(Math.floor((Math.log2(share) + 13) * 16), 0), 207);
const hist = (pxAt640) => { const h = new Array(208).fill(0); for (const px of pxAt640) h[bin(px / 640)] += 1; return h; };
const sizes = { octaves: 13, steps: 16, frames: [{ w: 1920, h: 1080, frames: 609 }, { w: 3040, h: 1368, frames: 424 }],
  classes: [
    { export_id: 0, name: "Человек", color: "#e5484d", hist: hist([6, 8, 10, 11, 12, 13, 14, 18, 22, 30]) },
    { export_id: 1, name: "Платформа", color: "#7ce2fe", hist: hist([150, 200, 260]) },
  ] };
const sets = [{ id: "s1", name: "Искра ×2", kind: "polygon", status: "ready", counts: { samples: 2227, train: 2132, val: 95 }, graph: null }];

const tags = Array.from({ length: 38 }, (_, i) => ({ id: `t${i}`, name: i === 7 ? "Ночь" : i === 8 ? "Зима" : `Таг ${i}`, images: 100 + i }));
const classes = [{ id: "c1", class_index: 0, name: "Человек", color: "#e5484d", annotations: 546 },
  { id: "c2", class_index: 1, name: "Платформа", color: "#7ce2fe", annotations: 121 }];
const project = { project: { id: "p", name: "Искра", code: "ISKRA", description: null, status: "ready", created_at: "", created_by: null },
  my_role: "admin", members: [], stats: { images: 1161, annotations: 667, size_bytes: 1e9, datasets: 1, classes: 2, tasks: 1 },
  datasets: [{ id: "d1", name: "Северный перегон", identifier: "d1", images_count: 1161, created_at: "" }] };
function preview(body) {
  const train = 1068, val = 93;
  const feeds = (body.feeds || []).flatMap((r) => r.bindings.map((b) => ({ part: r.part, position: r.position, source_node: null,
    source_name: "", feed: b.feed, images: b.feed === "tags" ? 40 * b.tag_ids.length : r.part === "train" ? train : val, samples: 0 })))
    .map((f) => ({ ...f, samples: f.images }));
  return { images: 1161, train, val, val_ratio: 0.08, dropped: 0, background: 0, no_size: 0, wrong_kind: 0, no_tag: 0, feeds,
    samples: feeds.reduce((a, f) => a + f.samples, 0), classes: [], groups: null, background_split: { train: 0, val: 0 },
    split_ms: 10, embeddings: null, warnings: [], kinds: { bbox: 412, polygon: 3274 } };
}

const errors = [], posted = [];
const browser = await chromium.launch({ channel: "chrome", args: ["--disable-features=LocalNetworkAccessChecks,LocalNetworkAccessChecksWebSockets"] });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
page.on("pageerror", (e) => errors.push(e.message));
page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
const settle = () => page.evaluate(async () => { await document.fonts.ready; });
const shot = (name) => page.screenshot({ path: fileURLToPath(new URL(name, out)) });

try {
  await mkdir(out, { recursive: true });
  await writeFile(harness, `
    import React from 'react';
    import {createRoot} from 'react-dom/client';
    import {MemoryRouter, Route, Routes} from 'react-router-dom';
    import RunDialog from './src/components/mag/runs/RunDialog';
    import SetWizard from './src/components/mag/sets/SetWizard';
    import './src/styles/common.css'; import './src/styles/tokens.css'; import './src/styles/ui.css';
    import './src/styles/layout.css';
    import '@fontsource/onest/400.css'; import '@fontsource/onest/500.css'; import '@fontsource/onest/600.css';
    const view = new URLSearchParams(location.search).get('view');
    createRoot(document.getElementById('root')).render(view === 'wizard'
      ? <MemoryRouter initialEntries={['/projects/ISKRA/training/new']}><Routes>
          <Route path="/projects/:code/training/new" element={<SetWizard />} /></Routes></MemoryRouter>
      : <MemoryRouter><RunDialog code="ISKRA" seed={{ setId: 's1' }} onClose={()=>{}} onStarted={(r)=>{window.started=r}} /></MemoryRouter>);
  `);
  await page.route("**/train-forms-check*", (route) => route.fulfill({ contentType: "text/html", body: `<meta charset="utf-8"><link rel="icon" href="data:,"><div id="root"></div>
    <script type="module">import RefreshRuntime from '/@react-refresh'; RefreshRuntime.injectIntoGlobalHook(window);
    window.$RefreshReg$=()=>{}; window.$RefreshSig$=()=>type=>type; window.__vite_plugin_react_preamble_installed__=true;</script>
    <script type="module" src="${harnessUrl}"></script>` }));
  await page.route("**/api/**", (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    const post = route.request().method() === "POST";
    if (!path.startsWith("/api/")) return route.continue();
    if (path === "/api/projects/ISKRA") return route.fulfill({ json: project });
    if (path === "/api/projects/ISKRA/classes") return route.fulfill({ json: { classes, superclasses: [], can_edit: true, can_manage: true } });
    if (path === "/api/projects/ISKRA/tags") return route.fulfill({ json: { tags } });
    if (path === "/api/projects/ISKRA/trainsets/preview") return route.fulfill({ json: preview(route.request().postDataJSON()) });
    if (path === "/api/projects/ISKRA/trainsets") return route.fulfill({ json: { sets, role: "admin" } });
    if (path === "/api/projects/ISKRA/trainsets/s1/sizes") return route.fulfill({ json: sizes });
    if (path === "/api/models") return route.fulfill({ json: { available: true, params, aug_defaults: { mosaic: 1.0 },
      models: [{ id: "yolo26s-seg", name: "YOLO26s-seg", task: "segment", size: "лёгкая", note: "", builtin: true, cached: true }] } });
    if (path === "/api/models/vram") return route.fulfill({ json: { want_mb: 9000, source: "estimate" } });
    if (path === "/api/projects/ISKRA/aug") return route.fulfill({ json: { graphs: [], mine: [], role: "admin" } });
    if (path === "/api/gpu") return route.fulfill({ json: { cards: [], devices: [] } });
    if (path === "/api/projects/ISKRA/runs" && post) {
      posted.push(route.request().postDataJSON());
      return route.fulfill({ status: 202, json: { id: "run", number: 3 } });
    }
    return route.fulfill({ status: 404, json: { error: "Unexpected API " + path } });
  });

  // ---------------- Окно запуска ----------------
  await page.goto(base + "/train-forms-check");
  const dialog = page.getByRole("dialog");
  // Название — в первом блоке, выше набора
  const nameBox = await dialog.getByLabel("Название обучения").boundingBox();
  const setBox = await dialog.getByRole("combobox", { name: "Набор" }).boundingBox();
  if (!(nameBox.y < setBox.y)) throw new Error("Название обучения не наверху: " + JSON.stringify({ nameBox, setBox }));
  await expect(dialog.getByLabel("Название обучения")).toHaveValue("Искра ×2 — yolo26s-seg");
  // Порог по умолчанию — «Минимально допустимый», 16 px; потери по классам и подсказка
  const level = dialog.getByRole("combobox", { name: "Оставлять объекты от уровня" });
  await expect(level).toContainText("Минимально допустимый");
  await expect(dialog.getByText("16 px — уровень «Минимально допустимый», 16–23 px: 2 × 2 ячейки P3.")).toBeVisible();
  const loss = dialog.locator(".mo-loss-t");
  await expect(loss.getByText("Человек")).toBeVisible();
  await expect(loss.locator("tr.heavy")).toContainText("70 %");
  await expect(dialog.getByText("1920×1080").first()).toBeVisible();
  await expect(dialog.getByText("от 48 px")).toBeVisible();
  await settle();
  await dialog.locator("[data-sec=small]").scrollIntoViewIfNeeded();
  await shot("1-run-small.png");
  // Подсказка «учить на … px» меняет размер входа
  await dialog.getByRole("button", { name: /Учить на 1280 px/ }).click();
  await expect(dialog.getByRole("group", { name: "Размер входа" }).getByRole("button", { name: /1280/ })).toHaveAttribute("aria-pressed", "true");
  // Свой размер — приложение пишет уровень, список показывает «Свой размер»
  const own = dialog.getByLabel("Или свой размер — меньшая сторона");
  await own.fill("12");
  await expect(dialog.getByText("12 px — уровень «Критически малый», 8–15 px: одна ячейка P3 (шаг 8 px).")).toBeVisible();
  await expect(level).toContainText("Свой размер");
  await dialog.getByRole("button", { name: "Запустить" }).click();
  await expect.poll(() => posted.length).toBe(1);
  const sent = posted[0].params;
  if (sent.imgsz !== 1280 || sent.min_object !== 12 || sent.min_object_mode !== "paint" || sent.min_object_val !== true) {
    throw new Error("Неверный порог в запуске: " + JSON.stringify(sent));
  }
  // «Не отбрасывать» — ноль, без режима и проверки
  await page.goto(base + "/train-forms-check");
  await page.getByRole("dialog").getByRole("combobox", { name: "Оставлять объекты от уровня" }).click();
  await page.getByRole("option", { name: /Не отбрасывать/ }).click();
  await expect(page.getByRole("dialog").getByText("Порог выключен")).toBeVisible();
  await page.getByRole("dialog").getByRole("button", { name: "Запустить" }).click();
  await expect.poll(() => posted.length).toBe(2);
  if (posted[1].params.min_object !== 0 || "min_object_mode" in posted[1].params || "min_object_val" in posted[1].params) {
    throw new Error("Неверный запуск без порога: " + JSON.stringify(posted[1].params));
  }
  // Узкий экран: итог под формой, окно в ширину экрана
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(base + "/train-forms-check");
  await expect(page.locator(".mo-loss-t")).toBeVisible();
  const mainBox = await page.locator(".rn-main").boundingBox();
  const sideBox = await page.locator(".rn-side").boundingBox();
  if (sideBox.y < mainBox.y + mainBox.height - 1) throw new Error("Итог наезжает на форму: " + JSON.stringify({ mainBox, sideBox }));
  const dlg = await page.getByRole("dialog").boundingBox();
  if (dlg.x < 0 || dlg.x + dlg.width > 390) throw new Error("Окно шире экрана: " + JSON.stringify(dlg));
  await shot("2-run-390.png");

  // ---------------- Мастер набора ----------------
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(base + "/train-forms-check?view=wizard");
  const kinds = page.getByRole("radiogroup", { name: "Вид разметки" });
  await expect(kinds.getByRole("radio", { name: /Рамки · детекция/ })).toBeChecked();
  await expect(kinds.getByText(/3\s686/)).toBeVisible();
  const kindBox = await kinds.boundingBox();
  const dsBox = await page.getByText("Датасеты", { exact: true }).boundingBox();
  if (!(kindBox.y < dsBox.y)) throw new Error("Вид разметки не первым");
  await kinds.getByRole("radio", { name: /Контуры · сегментация/ }).check();
  await expect(kinds.getByText(/3\s274/)).toBeVisible();
  await expect(page.locator(".tw-essentials")).toContainText("Контуры · сегментация");
  await page.getByRole("button", { name: /Дальше — деление/ }).click();
  await expect(page.getByRole("radiogroup", { name: "Как делить" }).getByRole("radio", { name: /С учётом классов/ })).toBeChecked();
  await page.getByRole("button", { name: /Дальше — аугментации/ }).click();
  // Строка «кадры с тагами»: справочника из 38 тагов в строке нет, только кнопка
  await page.getByRole("button", { name: /Строка: ещё граф или кадры по тагам/ }).click();
  await page.getByRole("combobox", { name: "Что кладём в train" }).nth(1).click();
  await page.getByRole("option", { name: /кадры с тагами/ }).click();
  await expect(page.locator(".tagp-add.need")).toHaveText("+ выбрать таги");
  if (await page.locator(".tagp-chip").count() > 1) throw new Error("В строке снова все таги: " + await page.locator(".tagp-chip").count());
  await expect(page.getByText("В строке «кадры с тагами» не выбран ни один таг")).toBeVisible();
  await expect(page.getByRole("button", { name: /Дальше — имя и сборка/ })).toBeDisabled();
  await page.locator(".tagp-add").click();
  await page.locator(".tagp-search").fill("ноч");
  await page.locator(".tagp-search").press("Enter");
  await expect(page.locator(".tagp-chip.on")).toContainText("Ночь");
  await expect(page.locator(".tagp-chip.on .tagp-n")).toHaveText("107");
  await expect(page.getByText("Завести таг")).toHaveCount(0);
  await page.locator(".tagp-search").fill("Зима");
  await page.locator(".tagp-search").press("Enter");
  await expect(page.locator(".tagp-chip.on")).toHaveCount(2);
  await expect(page.locator(".tagp-search")).toHaveValue("");
  await expect(page.getByText("Такого тага нет.")).toHaveCount(0);
  await settle();
  await shot("3-wizard-tags.png");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: /Дальше — имя и сборка/ })).toBeEnabled();
  await expect(page.getByText("выключаются целиком")).toHaveCount(0);
  await expect(page.getByText("Аугментации на лету (YOLO или онлайн-граф) выбираются при запуске обучения")).toBeVisible();

  const real = errors.filter((e) => !e.includes("404"));
  if (real.length) throw new Error("Ошибки страницы: " + real.join(" | "));
  console.log("PASS: название наверху, порог уровнем и своим размером, подсказка входа, запуск без порога, 390 px; мастер — вид разметки первым, таги без пелены");
} catch (error) {
  console.error("Ошибки браузера:", errors);
  await page.screenshot({ path: fileURLToPath(new URL("failure.png", out)), fullPage: true });
  throw error;
} finally {
  await browser.close();
  await unlink(harness).catch(() => {});
}
