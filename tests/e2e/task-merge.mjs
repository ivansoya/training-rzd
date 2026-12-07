// Слияние тасок с доски (решение 07.12.2026). Настоящая доска и окно, API изолирован: рабочие таски не изменяются.
import { chromium, expect } from "@playwright/test";
import { mkdir } from "node:fs/promises";
import { fileURLToPath } from "node:url";
const base = process.env.BASE || "http://127.0.0.1:5181";
const browser = await chromium.launch({ channel: "chrome" });
const page = await browser.newPage({ viewport: { width: 1440, height: 960 } });
const errors = [], unknown = new Set(), merges = [];
page.on("pageerror", (e) => errors.push(e.message));
const code = "TASKMERGECHECK", day = 864e5;
const ago = (days) => new Date(Date.now() - days * day).toISOString();
const project = { id: "project", code, name: "Проверка слияния", status: "ready", created_at: ago(60) };
const person = { id: "me", display_name: "Соя Иван" };
const datasets = [
  { id: "ds-left", name: "Левая камера", identifier: "left", images_count: 340, annotations_count: 0, created_at: ago(30) },
  { id: "ds-right", name: "Правая камера", identifier: "right", images_count: 120, annotations_count: 0, created_at: ago(30) },
];
const task = (id, status, name, o = {}) => ({ id, status, name, assignees: [person], created_at: ago(20), status_at: ago(2),
  last_at: ago(2), last_box_at: null, moves: ["queued", "in_progress", "done", "updating"], target_dataset: null, hidden: null, ...o });
const tasks = [
  task("left", "in_progress", "Левая камера, ноябрь", { target_dataset: { id: "ds-left", name: "Левая камера" } }),
  task("right", "done", "Правая камера, ноябрь", { target_dataset: { id: "ds-right", name: "Правая камера" } }),
  task("night", "queued", "Ночные проезды", { target_dataset: { id: null, name: "Ночные проезды" } }),
  task("old", "closed", "Закрыта вчера", { moves: [], status_at: ago(1) }),
];
const stats = { left: [420, 0, 2], right: [180, 120, 0], night: [60, 0, 1] };
const counts = { total: 10, new: 2, skipped: 0, annotated: 8, empty: 0, deleted: 0, accepted: 0 };
const summary = () => ({ counts, sources: { files: 10, cut: 0, uncut: 0, annotate: 0 },
  videos: { tracks: 0, boxes: 0, agent_done: 0, agent_left: 0 }, progress: { annotated: 8, changed: 0 } });
const out = new URL("./test-results/task-merge/", import.meta.url);
try {
  await mkdir(out, { recursive: true });
  await page.route("**/api/**", async (route) => {
    const request = route.request(), path = new URL(request.url()).pathname;
    if (!path.startsWith("/api/")) return route.continue();
    let data;
    if (path === "/api/auth/me") data = { user: { ...person, login: "check", hardware: null }, projects: [{ ...project, role: "admin", role_label: "Администратор" }] };
    else if (path === `/api/projects/${code}`) data = { project, my_role: "admin", members: [], datasets, classes: [], stats: { images: 0, annotations: 0, size_bytes: 0, datasets: 2, classes: 0, tasks: tasks.length } };
    else if (path === `/api/projects/${code}/tasks`) data = { tasks, can_create: true, is_admin: true };
    else if (path === `/api/projects/${code}/tasks/merge`) {
      const body = request.postDataJSON();
      if (body.preview) {
        const picked = tasks.filter((t) => body.task_ids.includes(t.id));
        data = {
          tasks: picked.map((t) => ({ id: t.id, name: t.name, status: t.status, frames: stats[t.id][0], accepted: stats[t.id][1], videos: stats[t.id][2] })),
          accepted: body.task_ids.includes("right") ? [{ id: "ds-right", name: "Правая камера", n: 120 }] : [],
        };
      } else {
        merges.push(body);
        for (const id of body.task_ids) if (id !== body.into) tasks.splice(tasks.findIndex((t) => t.id === id), 1);
        data = { task_id: body.into, frames: 180, videos: 0, moved: 120, missing: 0 };
      }
    }
    else if (/\/api\/tasks\/[^/]+\/summary$/.test(path)) data = summary();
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
  await expect(card("left")).toBeVisible();

  // Выбор: клик отмечает, а не открывает; закрытая не отмечается
  await page.getByRole("button", { name: "Слить таски" }).click();
  await expect(page.locator(".tb-pickbar")).toContainText("Отметьте таски");
  await card("left").click();
  await card("old").click();
  await expect(page).toHaveURL(new RegExp(`/projects/${code}/tasks$`));
  await expect(card("left")).toHaveClass(/\bpicked\b/);
  await expect(card("old")).not.toHaveClass(/\bpicked\b/);
  await expect(page.locator(".tb-pickbar").getByRole("button", { name: "Слить…" })).toBeDisabled();
  await card("right").click();
  await expect(page.locator(".tb-pickbar")).toContainText("выбрано 2");
  await page.screenshot({ path: fileURLToPath(new URL("pick.png", out)) });
  await page.locator(".tb-pickbar").getByRole("button", { name: "Слить…" }).click();

  // Окно: первая отмеченная остаётся, датасет — её, принятые чужого датасета предложено перенести
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("420 кадров");
  await expect(dialog.getByLabel("Какая таска останется")).toContainText("Левая камера, ноябрь");
  await expect(dialog.getByLabel("Датасет для новых кадров")).toContainText("Левая камера");
  await expect(dialog).toContainText("120 кадров лежат в «Правая камера».");
  await expect(dialog).toContainText("Перенести в «Левая камера»");
  await expect(dialog).toContainText("Исчезнут «Правая камера, ноябрь»");
  await expect(dialog.locator(".transfer-summary")).toContainText("180 кадров, 0 роликов");
  await page.screenshot({ path: fileURLToPath(new URL("dialog.png", out)) });
  await page.emulateMedia({ colorScheme: "dark" });
  await page.screenshot({ path: fileURLToPath(new URL("dialog-dark.png", out)) });
  await page.emulateMedia({ colorScheme: "light" });

  // Новая таска: нужно название; вернулись к левой и слили
  await dialog.getByLabel("Какая таска останется").click();
  await page.getByRole("option", { name: /Новая таска/ }).click();
  await expect(dialog.getByRole("button", { name: "Слить 2 таски" })).toBeDisabled();
  await dialog.getByLabel("Какая таска останется").click();
  await page.getByRole("option", { name: /Левая камера, ноябрь/ }).click();
  await dialog.getByRole("button", { name: "Слить 2 таски" }).click();
  await expect(page.locator(".ui-notice")).toContainText("Таски слиты");
  expect(merges).toEqual([{ task_ids: ["left", "right"], into: "left", target_dataset_id: "ds-left", target_dataset_name: null, move_accepted: true }]);
  await expect(card("right")).toHaveCount(0);
  await expect(page.locator(".tb-pickbar")).toHaveCount(0);
  await page.screenshot({ path: fileURLToPath(new URL("after.png", out)) });

  expect(errors).toEqual([]); expect([...unknown]).toEqual([]);
  console.log("PASS: board pick mode, merge dialog defaults, accepted-frames choice, merge request and board refresh");
} catch (e) {
  console.error({ url: page.url(), errors, unknown: [...unknown], text: (await page.locator("body").innerText()).slice(0, 2000) });
  throw e;
} finally { await browser.close(); }
