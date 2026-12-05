// Вход модели при экспорте RKNN/RJDM (05.12.2026): ширина и высота кратны 32, не больше входа обучения. API изолирован.
import { chromium, expect } from "@playwright/test";
import { mkdir } from "node:fs/promises";
import { fileURLToPath } from "node:url";
const base = process.env.BASE || "http://127.0.0.1:5181";
const browser = await chromium.launch({ channel: "chrome" });
const page = await browser.newPage({ viewport: { width: 1440, height: 960 } });
const errors = [], unknown = new Set(), posts = [];
page.on("pageerror", (e) => errors.push(e.message));
const code = "RKNNSIZECHECK", now = new Date().toISOString();
const project = { id: "project", code, name: "Проверка экспорта", status: "ready", created_at: now };
const person = { id: "me", display_name: "Соя Иван" };
const run = { id: "run-id", number: 14, name: "Искра, 3 набор, без мелких — yolo26s", status: "done", queue_reason: null, task: "detect",
  base_model: "yolo26s", imgsz: 960, device: "0", epochs: 100, current_epoch: 100, phase: null, current_batch: 0, total_batches: null,
  val_batch: 0, val_total: null, batch_metrics: null, best_epoch: 87, best_fitness: 0.42, best_metrics: { "metrics/mAP50(B)": 0.63 },
  spark: [], train_seconds: 8000, resumable: false, peak_vram_mb: 6218, has_weights: true, weights_bytes: 20348293, error: null,
  author: "Соя Иван", created_at: now, queued_at: now, started_at: now, finished_at: now,
  set: { id: "set", name: "Искра, 3 набор, без мелких", kind: "boxes", counts: null, graphs: [] }, params: { imgsz: 960 }, can_manage: true };
const out = new URL("./test-results/rknn-size/", import.meta.url);
const shot = (name) => page.locator(".ui-dialog, [role=dialog]").first().screenshot({ path: fileURLToPath(new URL(name, out)) });
try {
  await mkdir(out, { recursive: true });
  await page.route("**/api/**", async (route) => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname;
    if (!path.startsWith("/api/")) return route.continue();
    let data;
    if (path === "/api/auth/me") data = { user: { ...person, login: "check", hardware: null }, projects: [{ ...project, role: "admin", role_label: "Администратор" }] };
    else if (path === `/api/projects/${code}`) data = { project, my_role: "admin", members: [], datasets: [], classes: [], stats: { images: 0, annotations: 0, size_bytes: 0, datasets: 0, classes: 0, tasks: 0 } };
    else if (path === `/api/projects/${code}/runs/14` || path === `/api/projects/${code}/runs/run-id`) data = run;
    else if (path === `/api/projects/${code}/runs/run-id/epochs`) data = { epochs: [] };
    else if (path === `/api/projects/${code}/runs/run-id/rknn` && request.method() === "POST") {
      const body = request.postDataJSON();
      posts.push(body);
      data = { job: { id: "job-1", state: "queued", stage: "В очереди", name: `run-14-${body.variant}-${body.platform}-${body.width}x${body.height}.${body.format}`,
        platform: body.platform, variant: body.variant, format: body.format, samples: body.samples, width: body.width, height: body.height } };
      return route.fulfill({ status: 202, json: data });
    }
    else if (path === `/api/projects/${code}/runs/run-id/rknn`) data = url.searchParams.get("frames") ? { job: null, available: 2300 } : { job: posts.length ? { id: "job-1", state: "queued", stage: "В очереди", name: "run-14-int8-rk3588-960x544.rjdm", platform: "rk3588", variant: "int8", format: "rjdm", samples: 128, width: 960, height: 544 } : null };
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
  await page.goto(`${base}/projects/${code}/runs/14?export`);
  const width = page.getByLabel("Ширина входа"), height = page.getByLabel("Высота входа");
  const next = page.getByRole("button", { name: "Далее" });
  // По умолчанию — вход обучения квадратом
  await expect(width).toHaveValue("960");
  await expect(height).toHaveValue("960");
  await page.getByRole("button", { name: "16:9 · 960×544" }).click();
  await expect(height).toHaveValue("544");
  await page.emulateMedia({ colorScheme: "light" });
  await shot("step1.png");
  // Не кратно 32 и больше входа обучения — нельзя дальше
  await height.fill("500");
  await expect(page.getByRole("alert")).toContainText("кратные 32");
  await expect(next).toBeDisabled();
  await shot("step1-error.png");
  await height.fill("544");
  await width.fill("992");
  await expect(next).toBeDisabled();
  await width.fill("960");
  await expect(next).toBeEnabled();
  await next.click();
  await expect(page.getByText("RJDM · RK3566 · INT8 · 960×544")).toBeVisible();
  await page.getByRole("button", { name: "Начать экспорт" }).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toMatchObject({ width: 960, height: 544, format: "rjdm", variant: "int8" });
  await expect(page.getByText(/вход 960×544/)).toBeVisible();
  await shot("job.png");
  await page.emulateMedia({ colorScheme: "dark" });
  await shot("job-dark.png");

  expect(errors).toEqual([]); expect([...unknown]).toEqual([]);
  console.log("PASS: default square input, 16:9 preset, multiple-of-32 validation, width/height sent and shown in job");
} catch (e) {
  console.error({ url: page.url(), errors, unknown: [...unknown], posts, text: (await page.locator("body").innerText()).slice(0, 2000) });
  throw e;
} finally { await browser.close(); }
