// Скрытые таски на доске (решение 04.12.2026). Настоящая доска, API изолирован: рабочие таски не изменяются.
import { chromium, expect } from "@playwright/test";
import { mkdir } from "node:fs/promises";
import { fileURLToPath } from "node:url";
const base = process.env.BASE || "http://127.0.0.1:5181";
const browser = await chromium.launch({ channel: "chrome" });
const page = await browser.newPage({ viewport: { width: 1440, height: 960 } });
const errors = [], unknown = new Set(), hides = [];
page.on("pageerror", (e) => errors.push(e.message));
const code = "TASKHIDECHECK", day = 864e5;
const ago = (days) => new Date(Date.now() - days * day).toISOString();
const project = { id: "project", code, name: "Проверка скрытия", status: "ready", created_at: ago(60) };
const person = { id: "me", display_name: "Соя Иван" };
const task = (id, status, name, days, o = {}) => ({ id, status, name, assignees: [person], created_at: ago(60), status_at: ago(days),
  last_at: ago(days), last_box_at: null, moves: ["queued", "in_progress", "done", "updating"], target_dataset: null, hidden: null, ...o });
const tasks = [
  task("work", "in_progress", "Левая камера", 1),
  task("work-hid", "in_progress", "Правая камера, отложено", 3, { hidden: ago(2) }),
  task("done-new", "done", "Сдана на прошлой неделе", 5),
  task("done-old", "done", "Сдана месяц назад", 30),
  task("closed-new", "closed", "Закрыта вчера", 1, { moves: [] }),
  task("closed-old", "closed", "Закрыта в октябре", 40, { moves: [] }),
];
const counts = { total: 10, new: 2, skipped: 0, annotated: 8, empty: 0, deleted: 0, accepted: 0 };
const summary = () => ({ counts, sources: { files: 10, cut: 0, uncut: 0, annotate: 0 },
  videos: { tracks: 0, boxes: 0, agent_done: 0, agent_left: 0 }, progress: { annotated: 8, changed: 0 } });
const out = new URL("./test-results/task-hide/", import.meta.url);
const col = (name) => page.getByRole("region", { name, exact: true });
try {
  await mkdir(out, { recursive: true });
  await page.route("**/api/**", async (route) => {
    const request = route.request(), path = new URL(request.url()).pathname;
    if (!path.startsWith("/api/")) return route.continue();
    let data;
    if (path === "/api/auth/me") data = { user: { ...person, login: "check", hardware: null }, projects: [{ ...project, role: "admin", role_label: "Администратор" }] };
    else if (path === `/api/projects/${code}`) data = { project, my_role: "admin", members: [], datasets: [], classes: [], stats: { images: 0, annotations: 0, size_bytes: 0, datasets: 0, classes: 0, tasks: tasks.length } };
    else if (path === `/api/projects/${code}/tasks`) data = { tasks, can_create: true, is_admin: true };
    else if (/\/api\/tasks\/[^/]+\/summary$/.test(path)) data = summary();
    else if (/\/api\/tasks\/[^/]+\/hide$/.test(path) && request.method() === "POST") {
      const id = path.split("/")[3];
      hides.push(id);
      tasks.find((t) => t.id === id).hidden = new Date().toISOString();
      data = { ok: true };
    }
    else if (path.endsWith("/stream")) return route.fulfill({ contentType: "text/event-stream", body: ": test\n\n" });
    else if (path.endsWith("/live")) data = { runs: [] };
    else if (path === "/api/gpu") data = { staff: false, manage: false, level: null, cards: [], devices: [], cpu: { slots: 1, busy: 0, holders: [] }, queue: { mine: [], ahead: 0, total: 0, queue: [] }, live: { used: 0, soft: 1, hard: 1, peak: 0 }, settings: {} };
    else if (path === "/api/auto/sessions") data = { sessions: [] };
    else if (path === "/api/tasks/questions-inbox") data = { items: [], total: 0 };
    else if (path === "/api/friends") data = { friends: [], incoming: [], outgoing: [] };
    else if (path === "/api/invitations") data = { invitations: [] };
    else if (path === "/api/projects") data = { projects: [] };
    else { unknown.add(path); return route.fulfill({ status: 404, json: { error: "Unknown test route" } }); }
    return route.fulfill({ json: data });
  });
  await page.goto(`${base}/projects/${code}/tasks`);
  const card = (id) => page.locator(`.tb-card[href$="/${id}"]`);
  await expect(card("work")).toBeVisible();

  // Старше двух недель в «Готово» и «Закрыто» — в скрытых; свежие на виду
  await expect(card("done-new")).toBeVisible();
  await expect(card("done-old")).toHaveCount(0);
  await expect(card("closed-new")).toBeVisible();
  await expect(card("closed-old")).toHaveCount(0);
  // В «В работе» скрыта только явно скрытая
  await expect(card("work-hid")).toHaveCount(0);
  for (const name of ["Готово", "Закрыто", "В работе"]) await expect(col(name).locator(".tb-hid")).toContainText("1");
  await expect(col("На очереди").locator(".tb-hid")).toHaveCount(0);

  // Раскрыть «Скрытые» — карточка приглушена, кнопки «скрыть» у неё нет
  await col("Готово").locator(".tb-hid").click();
  await expect(card("done-old")).toBeVisible();
  await expect(card("done-old")).toHaveClass(/\bhid\b/);
  await expect(card("done-old").locator(".tb-hide")).toHaveCount(0);

  // Скрыть руками: таска не открывается, карточка уходит в «Скрытые» своей колонки
  await card("work").hover();
  await expect(card("work").locator(".tb-hide")).toBeVisible();
  await page.screenshot({ path: fileURLToPath(new URL("hover.png", out)) });
  await card("work").locator(".tb-hide").click();
  await expect(page).toHaveURL(new RegExp(`/projects/${code}/tasks$`));
  expect(hides).toEqual(["work"]);
  await expect(card("work")).toHaveCount(0);
  await expect(col("В работе").locator(".tb-hid")).toContainText("2");
  await expect(page.locator(".ui-notice")).toContainText("в скрытых");
  await col("В работе").locator(".tb-hid").click();
  await expect(card("work")).toHaveClass(/\bhid\b/);
  await page.screenshot({ path: fileURLToPath(new URL("board.png", out)), fullPage: true });
  await page.emulateMedia({ colorScheme: "dark" });
  await page.screenshot({ path: fileURLToPath(new URL("board-dark.png", out)), fullPage: true });

  expect(errors).toEqual([]); expect([...unknown]).toEqual([]);
  console.log("PASS: auto-hidden done/closed after 14 days; manual hide without navigation; hidden section per column");
} catch (e) {
  console.error({ url: page.url(), errors, unknown: [...unknown], text: (await page.locator("body").innerText()).slice(0, 2000) });
  throw e;
} finally { await browser.close(); }
