// API client for auth, friends, projects and invitations. Sessions live in an
// httpOnly cookie, so every call is a plain same-origin fetch.

import type { SavedShape } from "../components/mag/savedIds";
import type { RunView } from "../api/agents";

export interface AuthUser {
  id: string;
  email: string;
  login: string;
  display_name: string;
  // Право на железо: по нему раздел «Оборудование» показывает все карты. Роли в проекте про
  // данные, а это про машину, и смешивать их нельзя.
  /** Прежнее имя уровня «Управление» оборудованием. */
  is_staff: boolean;
  hardware: "view" | "manage" | null;
  created_at: string;
}

export interface ProjectMembership {
  id: string;
  name: string;
  code: string;
  role: "admin" | "editor" | "viewer";
  role_label: string;
}

export interface Me {
  user: AuthUser;
  projects: ProjectMembership[];
}

export interface Person {
  id: string;
  login: string;
  display_name: string;
  online?: boolean;
  last_seen_at?: string | null;
}

export interface FriendEntry {
  friendship_id: string;
  user: Person;
}

export interface FriendsInfo {
  friends: FriendEntry[];
  incoming: FriendEntry[];
  outgoing: FriendEntry[];
}

export interface ProjectSummary {
  id: string;
  name: string;
  code: string;
  description: string | null;
  status: ProjectStatus;
  role: string;
  role_label: string;
  members_count: number;
  members: { display_name: string; online: boolean }[];
  datasets_count: number;
  images_count: number;
  annotations_count: number;
  classes_count: number;
  /** Не закрытые таски. */
  tasks_open: number;
  /** Кадров с рамкой или осознанным фоном — доля «размечено» на плитке. */
  done_count: number;
  last_run: { name: string; status: string; epoch: number; epochs: number; at: string } | null;
  created_at: string;
}

export interface ProjectMemberInfo extends Person {
  role: string;
  role_label: string;
  joined_at: string;
  /** Боксов человека во всех кадрах проекта, включая таски. */
  boxes: number;
  last_box_at: string | null;
}

export type ProjectStatus = "importing" | "ready";

export interface ProjectDetail {
  project: {
    id: string;
    name: string;
    code: string;
    description: string | null;
    status: ProjectStatus;
    created_at: string;
    created_by: string | null;
  };
  my_role: string;
  members: ProjectMemberInfo[];
  stats: {
    images: number;
    annotations: number;
    size_bytes: number;
    datasets: number;
    classes: number;
    tasks: number;
  };
  datasets: {
    id: string;
    name: string;
    identifier: string;
    images_count: number;
    created_at: string;
  }[];
  classes: {
    class_index: number;
    name: string;
    color: string;
    superclass: string | null;
    annotations: number;
  }[];
  pending_invitations?: { id: string; user: Person; role: string; role_label: string; sent_at: string }[];
}

export interface InvitationItem {
  id: string;
  project: { name: string; code: string };
  role: string;
  role_label: string;
  invited_by: string | null;
}

// Thrown for any non-ok response; `code` carries machine-readable reasons
// (e.g. "email_unconfirmed"), `fields` — per-field validation messages.
export class ApiError extends Error {
  code?: string;
  email?: string;
  fields?: Record<string, string>;
  status?: number;
  /** Тело ответа целиком: 409 «stale» несёт в нём свежую разметку кадра. */
  data?: unknown;
  constructor(message: string, code?: string, fields?: Record<string, string>, email?: string, status?: number, data?: unknown) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.fields = fields;
    this.email = email;
    this.status = status;
    this.data = data;
  }
}

// Сессию отозвали (смена пароля в другой вкладке, выход на другом устройстве):
// любой ответ 401 сообщает об этом AuthGate, и тот возвращает на вход. Без
// этого страница жила со старым me и показывала рядом «Не выполнен вход» и
// «Проектов пока нет».
export const UNAUTHORIZED_EVENT = "mag:unauthorized";

// fetch без ответа сервера бросает TypeError «Failed to fetch» — по-английски
// и без смысла для человека.
export function errorText(e: unknown): string {
  return e instanceof TypeError
    ? "Нет связи с сервером. Проверьте сеть и повторите."
    : (e as Error).message;
}

async function asJson<T>(res: Response): Promise<T> {
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = data as {
      error?: string;
      code?: string;
      email?: string;
      errors?: Record<string, string>;
    };
    const message =
      err.error || (err.errors && Object.values(err.errors)[0]) || `HTTP ${res.status}`;
    if (res.status === 401) window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
    throw new ApiError(message, err.code, err.errors, err.email, res.status, data);
  }
  return data as T;
}

function post(path: string, body: unknown = {}): Promise<Response> {
  return send("POST", path, body);
}

function put(path: string, body: unknown = {}): Promise<Response> {
  return send("PUT", path, body);
}

function patch(path: string, body: unknown = {}): Promise<Response> {
  return send("PATCH", path, body);
}

function del(path: string): Promise<Response> {
  return fetch(`/api/${path}`, { method: "DELETE" });
}

function send(method: string, path: string, body: unknown): Promise<Response> {
  return fetch(`/api/${path}`, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

// --- auth ---

export async function fetchMe(): Promise<Me | null> {
  const res = await fetch("/api/auth/me");
  if (res.status === 401) return null;
  return asJson<Me>(res);
}

export async function login(identity: string, password: string): Promise<AuthUser> {
  const { user } = await asJson<{ user: AuthUser }>(
    await post("auth/login", { identity, password })
  );
  return user;
}

export async function register(fields: {
  email: string;
  login: string;
  display_name: string;
  password: string;
}): Promise<{ email: string }> {
  return asJson(await post("auth/register", fields));
}

export async function confirmEmail(token: string): Promise<{ login: string }> {
  return asJson<{ confirmed: boolean; login: string }>(await post("auth/confirm", { token }));
}

/** Опечатка в почте до подтверждения: тот же логин и пароль, новый адрес. */
export async function changePendingEmail(
  identity: string, password: string, email: string
): Promise<{ email: string }> {
  return asJson(await post("auth/change-email", { identity, password, email }));
}

export async function resendConfirmation(email: string): Promise<void> {
  await asJson(await post("auth/resend", { email }));
}

export async function logout(): Promise<void> {
  await asJson(await post("auth/logout"));
}

export async function changePassword(current: string, next: string): Promise<void> {
  await asJson(await post("auth/password", { current, new: next }));
}

// --- friends ---

export async function getFriends(): Promise<FriendsInfo> {
  return asJson(await fetch("/api/friends"));
}

// `accepted` — встречная заявка: человек уже звал нас, и добавление его в ответ
// сразу делает друзьями, а не отправляет новую заявку.
export async function addFriend(identity: string): Promise<{ accepted?: boolean }> {
  return asJson(await post("friends", { identity }));
}

export async function acceptFriend(friendshipId: string): Promise<void> {
  await asJson(await post(`friends/${friendshipId}/accept`));
}

export async function removeFriend(friendshipId: string): Promise<void> {
  await asJson(await fetch(`/api/friends/${friendshipId}`, { method: "DELETE" }));
}

// --- projects ---

export async function listProjects(): Promise<ProjectSummary[]> {
  const { projects } = await asJson<{ projects: ProjectSummary[] }>(
    await fetch("/api/projects")
  );
  return projects;
}

// Код проекта присваивает сервер, клиент его не предлагает.
export async function createProject(fields: {
  name: string;
  description: string;
  invites: { user_id: string; role: string }[];
}): Promise<{ code: string }> {
  return asJson(await post("projects", fields));
}

export async function getProject(code: string): Promise<ProjectDetail> {
  return asJson(await fetch(`/api/projects/${encodeURIComponent(code)}`));
}

export interface ProjectCost {
  images: number;
  annotations: number;
  tasks: number;
  train_sets: number;
  train_runs: number;
  // Что сейчас работает в проекте; пока не null, сервер удалять откажется.
  busy: string | null;
}

export async function getProjectCost(code: string): Promise<ProjectCost> {
  return asJson(await fetch(`/api/projects/${encodeURIComponent(code)}/cost`));
}

export async function updateProject(
  code: string, data: { name?: string; description?: string }
): Promise<{ name: string; description: string | null }> {
  return asJson(await patch(`projects/${encodeURIComponent(code)}`, data));
}

export async function deleteProject(code: string): Promise<void> {
  await asJson(await del(`projects/${encodeURIComponent(code)}`));
}

export async function setMemberRole(code: string, userId: string, role: string): Promise<void> {
  await asJson(await patch(`projects/${encodeURIComponent(code)}/members/${userId}`, { role }));
}

// Себя — значит выйти из проекта.
export async function removeMember(code: string, userId: string): Promise<void> {
  await asJson(await del(`projects/${encodeURIComponent(code)}/members/${userId}`));
}

export async function revokeInvitation(code: string, invitationId: string): Promise<void> {
  await asJson(await del(`projects/${encodeURIComponent(code)}/invitations/${invitationId}`));
}

export async function inviteToProject(
  code: string,
  identity: string,
  role: string
): Promise<void> {
  await asJson(await post(`projects/${encodeURIComponent(code)}/invite`, { identity, role }));
}

// --- invitations ---

export async function listInvitations(): Promise<InvitationItem[]> {
  const { invitations } = await asJson<{ invitations: InvitationItem[] }>(
    await fetch("/api/invitations")
  );
  return invitations;
}

export async function acceptInvitation(id: string): Promise<{ code: string }> {
  return asJson(await post(`invitations/${id}/accept`));
}

export async function declineInvitation(id: string): Promise<void> {
  await asJson(await post(`invitations/${id}/decline`));
}

// --- import of a YOLO archive into a project ---

export type ImportStatus =
  | "none"
  | "uploading"
  | "scanning"
  | "classes"
  | "writing"
  | "done"
  | "error";

export interface ScannedClass {
  class_index: number;
  yaml_name: string | null;
  annotations: number;
}

export interface ImportReport {
  archive_members: number;
  images: number;
  annotations: number;
  images_without_labels: number;
  splits: Record<string, number>;
  clipped: number;
  skipped: number;
  skipped_examples: { file: string; reason: string }[];
  classes: ScannedClass[];
}

export interface ImportState {
  status: ImportStatus;
  job_id?: string;
  error?: string;
  // Недокачанный архив: тот же файл, выбранный заново, продолжится с места.
  upload?: { id: string; name?: string; size?: number; received?: number };
  archive?: { name: string; size_bytes: number; upload_seconds: number };
  report?: ImportReport;
  /** Имя датасета, под которым записан импорт (после «done»). */
  dataset_name?: string;
  result?: {
    dataset_id: string;
    images: number;
    unreadable: number;
    orphan_boxes: number;
  };
}

export interface ImportPlan {
  dataset_name: string;
  superclasses: { name: string; color: string }[];
  classes: {
    class_index: number;
    name: string;
    color: string;
    superclass: string | null;
  }[];
}

export async function getImport(code: string): Promise<ImportState> {
  return asJson(await fetch(`/api/projects/${encodeURIComponent(code)}/import`));
}

// Архив уходит кусками по 16 МБ, каждый — отдельным коротким запросом.
// Одним запросом на 16 ГБ он не доезжал: сервер после последнего байта ещё
// минуты копирует файл, ответа нет, и прокси по дороге отдаёт 500, хотя на
// сервере всё дописалось. Сорвавшийся кусок шлётся заново; после обрыва тот
// же файл продолжается с места разрыва — сервер помнит, сколько дошло.
const CHUNK_RETRIES = 6;

function putChunk(
  url: string,
  blob: Blob,
  onSent: (bytes: number) => void
): Promise<{ received: number }> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", url);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.upload.onprogress = (e) => onSent(e.loaded);
    xhr.onload = () => {
      let data: { received?: number; error?: string } = {};
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        /* ignore */
      }
      if (xhr.status >= 200 && xhr.status < 300 && typeof data.received === "number") {
        resolve({ received: data.received });
      } else {
        reject(
          Object.assign(new ApiError(data.error || `HTTP ${xhr.status}`), {
            status: xhr.status,
            received: data.received,
          })
        );
      }
    };
    xhr.onerror = () =>
      reject(Object.assign(new ApiError("Связь с сервером прервалась."), { status: 0 }));
    xhr.send(blob);
  });
}

const pause = (ms: number) => new Promise((r) => setTimeout(r, ms));

// Повторяем то, что могло сорваться по дороге: обрыв, 5xx, таймаут. Отказ
// сервера по смыслу (4xx) повторять бессмысленно — он повторится.
function retriable(status: number | undefined): boolean {
  return status === undefined || status === 0 || status >= 500 || status === 408 || status === 429;
}

export async function uploadArchive(
  code: string,
  file: File,
  onProgress: (pct: number) => void
): Promise<{ job_id: string }> {
  const base = `/api/projects/${encodeURIComponent(code)}/import/upload`;
  const start = await asJson<{
    upload_id: string;
    chunk_bytes: number;
    received: number;
    size: number;
  }>(
    await fetch(base, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: file.name, size: file.size }),
    })
  );

  let offset = start.received;
  const chunk = Math.max(1 << 20, start.chunk_bytes);
  while (offset < file.size) {
    const end = Math.min(file.size, offset + chunk);
    let attempt = 0;
    for (;;) {
      try {
        const got = await putChunk(
          `${base}/${start.upload_id}?offset=${offset}`,
          file.slice(offset, end),
          (sent) => onProgress(Math.min(1, (offset + sent) / file.size))
        );
        offset = got.received;
        break;
      } catch (e) {
        const err = e as ApiError & { status?: number; received?: number };
        // Сервер знает больше нас — сколько байт лежит на самом деле.
        if (err.status === 409 && typeof err.received === "number") {
          offset = err.received;
          break;
        }
        attempt += 1;
        if (!retriable(err.status) || attempt >= CHUNK_RETRIES) throw err;
        await pause(Math.min(15000, 1000 * 2 ** (attempt - 1)));
      }
    }
  }
  onProgress(1);

  let attempt = 0;
  for (;;) {
    const res = await fetch(`${base}/${start.upload_id}/finish`, { method: "POST" }).catch(
      () => null
    );
    if (res && (res.ok || (res.status < 500 && res.status !== 408 && res.status !== 429))) {
      return asJson(res);
    }
    attempt += 1;
    if (attempt >= CHUNK_RETRIES) {
      if (res) return asJson(res);
      throw new ApiError("Связь с сервером прервалась на последнем шаге.");
    }
    await pause(Math.min(15000, 1000 * 2 ** (attempt - 1)));
  }
}

export async function commitImport(
  code: string,
  plan: ImportPlan
): Promise<{ job_id: string }> {
  return asJson(await post(`projects/${encodeURIComponent(code)}/import/commit`, plan));
}

export async function cancelImport(code: string): Promise<void> {
  await asJson(
    await fetch(`/api/projects/${encodeURIComponent(code)}/import`, {
      method: "DELETE",
    })
  );
}

// --- project datasets ---

// Геометрия в пикселях исходного кадра — на превью пересчитывается в проценты.
/** Объект разметки: бокс или полигон.
 *
 * `x/y/w/h` заполнены **всегда**, в том числе у полигона: это его охватывающая
 * рамка по всем частям сразу. Так всё, что умеет только прямоугольники —
 * счётчики, ленты кадров, просмотр, — продолжает работать, не зная о контурах,
 * и показывает объект рамкой. Что это на самом деле, говорит `kind`.
 */
export interface Box {
  x: number;
  y: number;
  w: number;
  h: number;
  class_index: number;
  name: string;
  color: string;
  kind?: "bbox" | "polygon";
  /** Кольца контура в пикселях изображения. У бокса их нет. */
  parts?: [number, number][][];
}

export interface DatasetImage {
  id: string;
  file_name: string;
  split: string;
  width: number | null;
  height: number | null;
  size_bytes: number | null;
  annotations: number;
  /** `id` — номер рамки в базе: сохранение по нему сохраняет автора. */
  boxes: (Box & { id?: string })[];
  /** Версия разметки: запись с устаревшей получает 409 «stale». */
  rev?: number;
  /** Решение разметчика по кадру; у кадров архива — «new». */
  task_status?: string;
  /** Есть у кадров из общей выдачи проекта. */
  dataset_name?: string;
  tags?: string[];
}

export interface DatasetStats {
  images: number;
  annotations: number;
  splits: Record<string, number>;
  without_annotations: number;
  per_image: number;
  resolutions: { width: number | null; height: number | null; count: number }[];
}

export interface DatasetDetail {
  dataset: { id: string; name: string; identifier: string; created_at: string };
  stats: DatasetStats;
  matched: number;
  my_role: string;
  images: DatasetImage[];
}

export interface DatasetQuery {
  split?: string;
  /** Номера классов: кадр подходит, если есть хоть один из них. */
  classes?: number[];
  empty?: boolean;
  sort?: "name" | "objects";
  limit?: number;
  offset?: number;
}

export async function getDataset(
  code: string,
  datasetId: string,
  params: DatasetQuery = {}
): Promise<DatasetDetail> {
  const q = new URLSearchParams();
  if (params.split) q.set("split", params.split);
  if (params.classes?.length) q.set("classes", params.classes.join(","));
  if (params.empty) q.set("empty", "1");
  if (params.sort) q.set("sort", params.sort);
  if (params.limit) q.set("limit", String(params.limit));
  if (params.offset) q.set("offset", String(params.offset));
  const suffix = q.toString() ? `?${q}` : "";
  return asJson(
    await fetch(
      `/api/projects/${encodeURIComponent(code)}/datasets/${datasetId}${suffix}`
    )
  );
}

// --- классы и суперклассы проекта ---

export interface LabelClass {
  id: string;
  class_index: number;
  name: string;
  color: string;
  superclass_id: string | null;
  superclass_name: string | null;
  // Таги класса — свой справочник, не таги кадров. Тагов может не быть вовсе
  tags?: { id: string; name: string }[];
  annotations: number;
  // Только у списка без ?dataset=: кадры и боксы по сплитам среди кадров датасетов
  images?: number;
  split?: { train: number; val: number; other: number };
}

export interface SuperclassItem {
  id: string;
  name: string;
  color: string;
  classes: number;
}

/** Таг классов в справочнике проекта; `classes` — у скольких классов стоит. */
export interface ClassTagItem {
  id: string;
  name: string;
  classes: number;
}

export interface ClassesInfo {
  classes: LabelClass[];
  superclasses: SuperclassItem[];
  class_tags?: ClassTagItem[];
  can_edit: boolean;
  // Судьба класса — только админу: удаление и перенос разметки необратимы и
  // трогают работу всех разметчиков разом.
  can_manage: boolean;
}

export async function getClasses(code: string): Promise<ClassesInfo> {
  return asJson(await fetch(`/api/projects/${encodeURIComponent(code)}/classes`));
}

export async function createClass(
  code: string,
  body: { name: string; color?: string; superclass_id?: string | null; tags?: string[] }
): Promise<LabelClass> {
  return asJson(await post(`projects/${encodeURIComponent(code)}/classes`, body));
}

/** Класс по имени из поиска редактора: создать, а такой уже есть — взять его. */
export async function ensureClass(code: string, name: string): Promise<LabelClass> {
  try {
    return await createClass(code, { name });
  } catch (e) {
    const found = (e as ApiError).data as { class?: LabelClass } | undefined;
    if ((e as ApiError).code === "name_taken" && found?.class) return found.class;
    throw e;
  }
}

export async function updateClass(
  code: string,
  id: string,
  /** `tags` — имена: таги класса станут ровно такими, новых сервер заведёт в справочнике. */
  patch: { name?: string; color?: string; superclass_id?: string | null; tags?: string[] }
): Promise<LabelClass> {
  return asJson(
    await fetch(`/api/projects/${encodeURIComponent(code)}/classes/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    })
  );
}

export async function renameClassTag(code: string, id: string, name: string): Promise<{ id: string; name: string }> {
  return asJson(
    await fetch(`/api/projects/${encodeURIComponent(code)}/class-tags/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    })
  );
}

/** Классы и разметка целы — таг снимается со всех классов. */
export async function deleteClassTag(code: string, id: string): Promise<{ classes_untagged: number }> {
  return asJson(
    await fetch(`/api/projects/${encodeURIComponent(code)}/class-tags/${id}`, { method: "DELETE" })
  );
}

// Чем занят класс. Спрашиваем ДО того, как человек решит его судьбу: диалогу
// нужны числа по всем трём таблицам, а не одно поле из списка классов,
// загруженного вместе со страницей и, возможно, устаревшего.
export interface ClassUsage {
  class_id: string;
  name: string;
  annotations: number;
  video_tracks: number;
  video_keys: number;
  video_singles: number;
  tasks: { id: string; name: string; status: TaskStatus }[];
  train_sets: number;
  unbuilt_sets: string[];
  // Приходит только когда спрашивали с целевым классом: кадры, где разметка
  // обоих классов уже есть, — там после слияния будут дубли.
  overlap_images?: number;
  target_id?: string;
}

export async function getClassUsage(
  code: string,
  id: string,
  targetId?: string
): Promise<ClassUsage> {
  const q = targetId ? `?target=${encodeURIComponent(targetId)}` : "";
  return asJson(
    await fetch(
      `/api/projects/${encodeURIComponent(code)}/classes/${id}/usage${q}`
    )
  );
}

export interface ClassMoved {
  moved: {
    annotations: number;
    video_tracks: number;
    video_keys: number;
    video_singles: number;
  };
  overlap_images: number;
  source_deleted: boolean;
  target_id: string;
}

// Отдать разметку класса другому классу. `deleteSource` превращает перенос в
// слияние: разметка уезжает, исходный класс исчезает.
export async function moveClass(
  code: string,
  id: string,
  targetId: string,
  deleteSource: boolean
): Promise<ClassMoved> {
  return asJson(
    await post(`projects/${encodeURIComponent(code)}/classes/${id}/move`, {
      target_id: targetId,
      delete_source: deleteSource,
    })
  );
}

// Без confirm сервер отвечает 409 и числами под удаление — цену называем до
// того, как что-то исчезнет. Интерфейс числа уже знает из `usage`, поэтому
// шлёт confirm сразу; 409 остаётся страховкой для того, кто ходит в API мимо.
export async function deleteClass(
  code: string,
  id: string,
  confirm = false
): Promise<{
  deleted_annotations: number;
  deleted_tracks: number;
  deleted_keys: number;
  deleted_singles: number;
}> {
  const q = confirm ? "?confirm=1" : "";
  return asJson(
    await fetch(`/api/projects/${encodeURIComponent(code)}/classes/${id}${q}`, {
      method: "DELETE",
    })
  );
}

export async function createSuperclass(
  code: string,
  body: { name: string; color?: string }
): Promise<SuperclassItem> {
  return asJson(await post(`projects/${encodeURIComponent(code)}/superclasses`, body));
}

export async function updateSuperclass(
  code: string,
  id: string,
  patch: { name?: string; color?: string }
): Promise<SuperclassItem> {
  return asJson(
    await fetch(`/api/projects/${encodeURIComponent(code)}/superclasses/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    })
  );
}

export async function deleteSuperclass(
  code: string,
  id: string
): Promise<{ classes_ungrouped: number }> {
  return asJson(
    await fetch(`/api/projects/${encodeURIComponent(code)}/superclasses/${id}`, {
      method: "DELETE",
    })
  );
}

// --- таски и разметка ---

export type TaskStatus = "queued" | "in_progress" | "done" | "updating" | "closed";

export interface TaskCounts {
  total: number;
  new: number;
  skipped: number;
  annotated: number;
  empty: number;
  deleted: number;
  accepted: number;
  /** Решённые копии кадров датасета: лягут на исходники, а не уйдут в датасет таски. */
  copies_decided?: number;
  /** Кадры размечаемых роликов в датасете: во вкладку «Кадры» они не входят, и счёт у них свой. */
  video_accepted?: number;
  /** Часть «new»: кадры с рамками агента, которые ещё никто не принял. */
  agent?: number;
  /** Кадры размечаемых роликов (рождаются сдачей) теми же состояниями — сданная таска показывает все. */
  video?: Omit<TaskCounts, "accepted" | "video_accepted" | "video">;
}

export interface TaskPerson {
  id: string;
  display_name: string;
}

/** Что можно мне в этой таске — считает сервер (`common/task_rights.py`, решение 12.10.2026). */
export interface TaskRights {
  /** Работа над кадрами: разметка, состояния кадров, агенты. Только «в работе». */
  edit: boolean;
  /** Источники: загрузка, нарезка, удаление ролика, таги ролика, имя. На очереди тоже. */
  fill: boolean;
  /** Таги кадра: как edit, а админ — всегда. */
  tag_frames: boolean;
  /** Куда я могу перевести таску. */
  moves: TaskStatus[];
  /** Менять состав исполнителей. */
  assign: boolean;
}

export interface TaskSummary {
  id: string;
  name: string;
  status: TaskStatus;
  status_label: string;
  /** Пусто — ничья: с очереди её возьмёт любой редактор. */
  assignees: TaskPerson[];
  rights: TaskRights;
  target_dataset: { id: string | null; name: string } | null;
  created_at: string;
  created_by: string | null;
  /** С какого момента таска в нынешнем состоянии. */
  status_at: string;
  counts: TaskCounts;
  /** Работа идущей сдачи (кадры роликов достаются фоном); пока она есть — таска только для просмотра. */
  handover?: string | null;
}

/** Карточка доски без счётчиков — лёгкий список проекта, приходит сразу. */
export interface TaskLight extends Omit<TaskSummary, "counts" | "rights"> {
  last_box_at: string | null;
  /** По нему колонки сортируются — потому он в лёгком списке, а не в счётчиках. */
  last_at: string;
  /** Куда карточку можно перетащить — те же переходы, что у кнопок таски. */
  moves: TaskStatus[];
  /** Когда скрыли руками; смена состояния скрытие снимает — тогда null. */
  hidden?: string | null;
  /** Можно ли пополнять — «В таску ▾» в датасете. */
  fill?: boolean;
  /** Идущий по таске агент — значок на карточке; null — не идёт. */
  agent?: Pick<RunView, "status" | "mode" | "cpu" | "processed" | "total" | "rate"> | null;
  /** Открытые вопросы в разметке: сколько, кто и когда писал последним (решение 29.10.2026). */
  questions?: { open: number; last_at: string; last_by?: string | null } | null;
}

/** Счётчики карточки доски: по одному запросу на таску. */
export interface TaskStats {
  counts: TaskCounts;
  sources: { files: number; dataset?: number; cut: number; uncut: number; annotate: number };
  /** Ролики на разметку: треки, проверенные рамки и проверка агента по кадрам. */
  videos: { tracks: number; boxes: number; agent_done: number; agent_left: number };
  /** Подтверждённые кадры, включая фон и видео; изменения от начала текущего цикла.
   * null — исходный снимок ещё не записывался (старый цикл изменения). */
  progress?: { annotated: number; changed: number | null };
  /** Работа идущей сдачи; null — не сдаётся. */
  handover?: string | null;
}

// План нарезки ролика, а не история: кадры таски приводятся к нему.
export interface CutSegment {
  start_ms: number;
  end_ms: number;
  step_ms: number;
}

/** Что делают с роликом. Выбирается при загрузке и дальше не меняется:
 *  «cut» — режем на кадры и размечаем их, «annotate» — размечаем сам ролик. */
export type VideoMode = "cut" | "annotate";

/** Готов ли ролик к работе и что с ним делают прямо сейчас. */
export interface VideoPrepare {
  /** Воркер сейчас чем-то занят по этому ролику. */
  busy: boolean;
  stage: string | null;
  /** То же по-человечески: «нарезаю на куски». */
  stage_text: string | null;
  processed: number;
  total: number;
  /** Можно ли открывать редактор. У нарезки всегда да: участки выбирают по
   *  самому файлу. У разметки — только когда есть таблица кадров и перегоны. */
  ready: boolean;
  error: string | null;
}

export interface TaskVideoItem {
  id: string;
  /** Таги ролика. Достаются каждому кадру, нарезанному ПОСЛЕ правки: таг
   *  кадра это снимок, а не ссылка на ролик. */
  tag_ids: string[];
  prepare: VideoPrepare;
  file_name: string;
  duration_ms: number | null;
  fps: number | null;
  width: number | null;
  height: number | null;
  size_bytes: number | null;
  mode: VideoMode;
  frame_count: number | null;
  segments: CutSegment[];
  frames: number;
  /** Сколько нарезанных кадров ролика не тронуто — их возьмёт агент. */
  fresh: number;
  /** Сколько объектов ведётся на размечаемом ролике. */
  tracks: number;
  /** Сколько кадров ролика в датасете — с прошлых сдач. */
  accepted: number;
  created_at: string;
}

/** Один трек в сводке ролика: как он ведётся и сколько кадров даст при сдаче. */
export interface PendingObject {
  class_index: number | null;
  /** Имя и цвет класса приходят с планом: в сводке таски классы считаются по
   *  уже созданным аннотациям, а у ролика до сдачи их нет. */
  class_name: string | null;
  class_color: string | null;
  start: number;
  end: number;
  keys: number;
  step: number;
  interpolate: boolean;
  /** Сколько отрезков невидимости на этом треке. */
  hidden: number;
  frames: number;
  /** Этот трек посчитать не вышло — он и мешает сдать таску. */
  error: string | null;
}

export interface PendingVideo {
  video_id: string;
  file_name: string;
  /** Всего кадров уйдёт при сдаче — вместе с фоновыми. */
  frames: number;
  boxes: number;
  /** Сколько из `frames` уйдёт фоновыми примерами. */
  empty: number;
  tracks?: number;
  /** Одиночная разметка: фигуры, живущие на своём кадре. */
  singles?: number;
  objects?: PendingObject[];
  /** План целиком не считается: сдать таску не выйдет, пока не поправят. */
  error?: string;
  /** Кадров уйдёт с непроверенной разметкой агента. */
  unchecked?: number;
}

/** Лёгкая часть страницы таски: шапка, паспорт без чисел, ролики, таги. Числа — `TaskNumbers`. */
export interface TaskDetail extends Omit<TaskSummary, "counts"> {
  project: { code: string; name: string };
  is_admin: boolean;
  videos: TaskVideoItem[];
  /** Какие блоки есть: кадров у источника всего (`total`, с бракованными), без брака (`frames`)
   *  и когда пришёл первый. Ключ — «files» или идентификатор ролика. Блоки встают сразу и не прыгают. */
  sources: Record<string, { total: number; frames: number; first_at: string | null;
    /** У копий кадров датасета — из каких датасетов исходники. */
    datasets?: { id: string; name: string; n: number }[] }>;
  /** Справочник тагов проекта. Едет вместе с таской: его спрашивают три места
   *  на одной странице — карточка ролика, карточка загрузки и редактор. */
  tags: { id: string; name: string }[];
}

/** Счётчики страницы таски: паспорт, блоки кадров, классы. */
export interface TaskRemaining {
  total: number;
  not_exported: number;
  skipped: number;
  review: number;
  questions: number;
}

export interface TaskNumbers {
  counts: TaskCounts;
  remaining?: TaskRemaining;
  from_files: number;
  /** Разбивка кадров по источникам: ключ — «files» или идентификатор ролика.
   *  Считается на сервере, потому что клиент видит лишь первую страницу. */
  by_source: Record<string, {
    new?: number; annotated?: number; empty?: number; skipped?: number;
    deleted?: number; accepted?: number; agent?: number; reviewed?: number; first_at?: string;
  }>;
  classes: { class_index: number; name: string; color: string; annotations: number }[];
}

export function videoStripUrl(taskId: string, videoId: string): string {
  return `/api/tasks/${taskId}/videos/${videoId}/strip`;
}

/** Убрать ролик вместе со всем, что из него нарезано.
 *
 * Принятые в датасет кадры остаются: это данные проекта, а не черновик таски.
 * Сколько осталось — в ответе.
 */
export async function deleteTaskVideo(
  taskId: string,
  videoId: string
): Promise<{ removed: number; kept_accepted: number; file_name: string }> {
  return asJson(await del(`tasks/${taskId}/videos/${videoId}`));
}

export function videoFileUrl(taskId: string, videoId: string): string {
  return `/api/tasks/${taskId}/videos/${videoId}/file?browser=1`;
}

// «empty» — фоновый кадр, объектов нет осознанно; «deleted» — забракован, но
// виден в таске до её закрытия.
export type ImageTaskStatus =
  | "new"
  | "skipped"
  | "annotated"
  | "empty"
  | "deleted";

export interface TaskImage {
  id: string;
  file_name: string;
  width: number | null;
  height: number | null;
  size_bytes: number | null;
  task_status: ImageTaskStatus;
  my_edited_at?: string | null;
  human_edited?: boolean;
  agent_empty?: boolean;
  agent_question?: boolean;
  accepted: boolean;
  source_video_id: string | null;
  source_time_ms: number | null;
  /** Таги кадра. Правятся в редакторе разметки, по одному кадру — и после
   *  того, как кадр ушёл в датасет, тоже. */
  tag_ids: string[];
  annotations: number;
  boxes: TaskBox[];
  /** Версия разметки: запись с устаревшей получает 409 «stale». */
  rev?: number;
  /** Копия кадра датасета: что она правит (решения 14.10.2026). */
  origin?: { image_id: string; dataset_id: string | null; dataset_name: string | null };
  /** Кадр датасета в «Фокусе» датасета: сплит, датасет, откуда пришёл и чья копия его держит. */
  split?: string;
  dataset_name?: string;
  origin_task?: { id: string; name: string; status: string } | null;
  held?: { task_id: string; name: string } | null;
}

/** Рамка кадра таски с подписью. `agent` — версия агента: при `source`
 *  «model» рамку поставил он, при «human» человек поправил рамку агента. */
export type TaskBox = Box & {
  id: string;
  source: string;
  /** Рамка агента ждёт проверки человеком. */
  pending?: boolean;
  /** Уверенность агента — у рамок агента. */
  conf?: number | null;
  author?: string | null;
  /** Агент, поставивший рамку (`id` — агент целиком: по нему группы на проверке). */
  agent?: BoxAgent | null;
  /** Кто снял рамку агента с проверки. */
  reviewer?: string | null;
};

export interface BoxAgent {
  id?: string;
  name: string;
  version: number;
}

export interface Segment {
  start_ms: number;
  end_ms: number;
  step_ms: number;
}

export async function listTasks(
  code: string
): Promise<{ tasks: TaskLight[]; can_create: boolean; is_admin: boolean }> {
  return asJson(await fetch(`/api/projects/${encodeURIComponent(code)}/tasks`));
}

export async function getTaskStats(id: string): Promise<TaskStats> {
  return asJson(await fetch(`/api/tasks/${id}/summary`));
}

export async function createTask(
  code: string,
  body: {
    name: string;
    /** Без поля — автор; пустой список — ничья таска. */
    assignees?: string[];
    target_dataset_id?: string | null;
    target_dataset_name?: string | null;
    /** Таска из датасета: кадры уходят в неё копиями той же записью. */
    image_ids?: string[];
  }
): Promise<TaskSummary & { taken?: { added: number; busy: { task_id: string; name: string; n: number }[] } }> {
  return asJson(await post(`projects/${encodeURIComponent(code)}/tasks`, body));
}

export async function getTask(id: string): Promise<TaskDetail> {
  return asJson(await fetch(`/api/tasks/${id}`));
}

export async function getTaskNumbers(id: string): Promise<TaskNumbers> {
  return asJson(await fetch(`/api/tasks/${id}/counts`));
}

/** Что уйдёт из ролика при сдаче; null — ничего (или таска уже сдана). */
export async function getVideoPending(taskId: string, videoId: string): Promise<PendingVideo | null> {
  return (await asJson<{ pending: PendingVideo | null }>(await fetch(`/api/tasks/${taskId}/videos/${videoId}/pending`))).pending;
}

/** Итог смены состояния. «Готово» и «Закрыто» с роликами идут фоном: тогда ответ — только `job_id`,
 *  а итог (те же поля плюс счёт роликов) — в результате работы. */
export interface StatusResult {
  job_id?: string;
  remaining?: TaskRemaining;
  accepted?: number;
  dataset?: string;
  removed_images?: number;
  removed_videos?: number;
  /** Кадры роликов: новых, обновлено на месте, убрано, правленых в датасете оставлено. */
  created?: number;
  updated?: number;
  removed?: number;
  kept_edited?: number;
  /** Ждут проверки агента: бывшие в датасете остались прежними, новые — черновиками. */
  waiting?: number;
  unchecked?: number;
  /** Копии кадров датасета: легли на место, убраны из датасета (брак), правленые в датасете, ждут агента. */
  copies?: { placed: number; removed: number; edited: number; waiting: number };
}

export async function setTaskStatus(id: string, status: TaskStatus): Promise<StatusResult> {
  return asJson(await post(`tasks/${id}/status`, { status }));
}

/** Убрать карточку в «Скрытые» своей колонки — для всех; вернёт её смена состояния. */
export async function hideTask(id: string): Promise<void> {
  await asJson(await post(`tasks/${id}/hide`, {}));
}

export async function transferTaskCut(id: string, name: string, videoIds: string[]): Promise<{ task_id: string }> {
  return asJson(await post(`tasks/${id}/cut-transfer`, { name, video_ids: videoIds }));
}

/** Что сольётся: у каждой таски кадры, принятые и ролики; принятые — по датасетам. */
export interface MergePreview {
  tasks: { id: string; name: string; status: TaskStatus; frames: number; accepted: number; videos: number }[];
  accepted: { id: string; name: string; n: number }[];
}

export async function previewTaskMerge(code: string, taskIds: string[]): Promise<MergePreview> {
  return asJson(await post(`projects/${encodeURIComponent(code)}/tasks/merge`, { task_ids: taskIds, preview: true }));
}

/** Слить таски в одну (`into`) или в новую (`into` null и `name`). Админ проекта. */
export async function mergeTasks(code: string, body: {
  task_ids: string[];
  into: string | null;
  name?: string;
  target_dataset_id?: string | null;
  target_dataset_name?: string | null;
  /** Уже принятые кадры — в датасет новых кадров. */
  move_accepted: boolean;
}): Promise<{ task_id: string; frames: number; videos: number; moved: number; missing: number }> {
  return asJson(await post(`projects/${encodeURIComponent(code)}/tasks/merge`, body));
}

export async function assignTask(id: string, assignees: string[]): Promise<TaskSummary> {
  return asJson(
    await fetch(`/api/tasks/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ assignees }),
    })
  );
}

export interface TaskImageQuery {
  status?: string; limit?: number; offset?: number; source?: string; image?: string;
  review?: "all" | "new" | "done";
  order?: "name";
  tag_ids?: string[];
}

function taskImageParams(params: TaskImageQuery) {
  const q = new URLSearchParams();
  if (params.image) q.set("image", params.image);
  if (params.status) q.set("status", params.status);
  if (params.review) q.set("review", params.review);
  if (params.order) q.set("order", params.order);
  if (params.tag_ids?.length) q.set("tags", params.tag_ids.join(","));
  // «files» — загруженные файлами, иначе идентификатор ролика.
  if (params.source) q.set("source", params.source);
  if (params.limit) q.set("limit", String(params.limit));
  if (params.offset) q.set("offset", String(params.offset));
  return q;
}

export async function getTaskImages(
  id: string,
  params: TaskImageQuery = {},
  signal?: AbortSignal
): Promise<{ matched: number; counts: TaskCounts; review_counts?: { new: number; done: number } | null; images: TaskImage[] }> {
  const q = taskImageParams(params);
  return asJson(await fetch(`/api/tasks/${id}/images?${q}`, { signal }));
}

export type TaskEditorImage = Pick<TaskImage, "id" | "file_name" | "task_status" | "agent_empty" |
  "agent_question" | "human_edited" | "my_edited_at" | "annotations" | "tag_ids"> & {
  class_indices: number[];
  has_pending: boolean;
};

type TaskEditorIndexRow = [id: string, name: string, status: TaskImage["task_status"], empty: boolean,
  pending: boolean, asked: boolean, edited: boolean, myEdit: string | null, annotations: number,
  classes: number[], tags: string[]];

export async function getTaskEditorIndex(id: string, params: TaskImageQuery, signal: AbortSignal) {
  const q = taskImageParams(params);
  q.set("editor_index", "1");
  const { index, video_order } = await asJson<{ index: TaskEditorIndexRow[]; video_order?: boolean }>(
    await fetch(`/api/tasks/${id}/images?${q}`, { signal })
  );
  const rows: TaskEditorImage[] = index.map(([id, file_name, task_status, agent_empty, has_pending, agent_question,
    human_edited, my_edited_at, annotations, class_indices, tag_ids]) => ({
    id, file_name, task_status, agent_empty, has_pending, agent_question, human_edited, my_edited_at,
    annotations, class_indices, tag_ids,
  }));
  return { rows, videoOrder: video_order };
}

export async function getTaskEditorWindow(id: string, ids: string[], signal: AbortSignal): Promise<TaskImage[]> {
  const q = new URLSearchParams({ editor_ids: ids.join(","), limit: "100" });
  const { images } = await asJson<{ images: TaskImage[] }>(await fetch(`/api/tasks/${id}/images?${q}`, { signal }));
  return images;
}

/** Загрузить кадры в таску.
 *
 * `tags` — по набору на каждый файл, в том же порядке. «Всем один набор» и
 * «каждому свой» для сервера одно и то же: карточка загрузки уже решила, что
 * кому, и второго понятия на проводе заводить незачем.
 */
export function uploadTaskImages(
  id: string,
  files: File[],
  onProgress: (pct: number) => void,
  tags?: string[][]
): Promise<{ added: number; skipped: number; counts: TaskCounts }> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/tasks/${id}/images`);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress(e.loaded / e.total);
    };
    xhr.onload = () => {
      let data: Record<string, unknown> = {};
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        /* ignore */
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(data as never);
      } else {
        reject(new ApiError((data.error as string) || `HTTP ${xhr.status}`));
      }
    };
    xhr.onerror = () => reject(new ApiError("Не удалось передать файлы."));
    const form = new FormData();
    files.forEach((f) => form.append("files", f));
    if (tags) form.append("tags", JSON.stringify(tags));
    xhr.send(form);
  });
}

export function uploadTaskVideo(
  id: string,
  file: File,
  onProgress: (pct: number) => void,
  mode: VideoMode = "cut"
): Promise<TaskVideoItem> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/tasks/${id}/videos`);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress(e.loaded / e.total);
    };
    xhr.onload = () => {
      let data: Record<string, unknown> = {};
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        /* ignore */
      }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data as never);
      else reject(new ApiError((data.error as string) || `HTTP ${xhr.status}`));
    };
    xhr.onerror = () => reject(new ApiError("Не удалось передать видео."));
    const form = new FormData();
    form.append("file", file);
    // Режим фиксируется на загрузке и потом не меняется — сервер это проверяет.
    form.append("mode", mode);
    xhr.send(form);
  });
}

export interface CutEstimate {
  frames?: number;
  size_bytes?: number;
  error?: string;
  // Разница плана и таски: что добавится, что исчезнет и что защищено.
  add?: number;
  remove?: number;
  remove_annotated?: { ms: number; boxes: number }[];
  kept_accepted?: number;
  existing?: number[];
  doomed?: number[];
}

export async function estimateCut(
  taskId: string,
  videoId: string,
  segments: Segment[]
): Promise<CutEstimate> {
  return asJson(await post(`tasks/${taskId}/videos/${videoId}/estimate`, { segments }));
}

export async function cutVideo(
  taskId: string,
  videoId: string,
  segments: Segment[]
): Promise<{ job_id: string }> {
  return asJson(await post(`tasks/${taskId}/videos/${videoId}/cut`, { segments }));
}

// --- разметка видео по кадрам ---
// Кадр адресуется номером, а не временем: currentTime у <video> не даёт
// номера, и «тот самый кадр» из-за этого не воспроизводится.

export function videoFrameUrl(taskId: string, videoId: string, frameNo: number): string {
  return `/api/tasks/${taskId}/videos/${videoId}/frame?n=${frameNo}`;
}

/** Отрезок ступени: целые группы кадров от опорного, границы объявил сервер. */
export interface ClipSegment {
  n: number;
  /** Номер первого кадра. Клиент его не вычисляет — он его читает. */
  first: number;
  count: number;
  /** Байты отрезка в файле ступени, включительно: ровно их и просят по Range. */
  start: number;
  end: number;
}

/** Таблица пакетов ступени: по ней клиент вырезает кадры из байтов отрезка. */
export interface ClipTable {
  quality: string;
  /** Метка файла ступени, уходит в адрес отрезка: пересжатая ступень не возьмёт байты из кэша. */
  tag: string;
  codec: string;
  /** avcC/hvcC в base64 — описание потока для декодера. */
  description: string;
  width: number;
  height: number;
  segments: ClipSegment[];
  /** Номера опорных кадров. */
  keys: number[];
  /** Размер кадра i (порядок разжатия здесь равен порядку показа). */
  sizes: number[];
  /** Сколько байт чужого (звук, заголовки) лежит перед кадром i. */
  gaps: number[];
}

/** Ступень качества: исходное или уменьшенное, как у видеосервисов. */
export interface ClipQuality {
  id: string;
  label: string;
  height: number | null;
  /** Файл и таблица готовы. Только такую ступень и предлагают выбрать. */
  ready: boolean;
  failed: boolean;
  /** Почему «Исходное» не отдаётся по частям (кодек, B-кадры, контейнер). */
  reason: string | null;
  /** Сколько процентов ступени уже сжато, пока она готовится. */
  percent: number | null;
  /** Строка кодека для VideoDecoder: по ней решают, разжимает ли браузер. */
  codec: string | null;
  bitrate: number | null;
}

/** Что сейчас делает воркер с этим роликом. */
export interface ClipProgress {
  kind: string;
  quality: string | null;
  status: string;
  processed: number;
  total: number;
}

export interface ClipManifest {
  status: "ready";
  /** Отпечаток таблицы кадров: с ним уезжает план при закрытии разметки. */
  version: string;
  /** Точное число кадров, а не прикидка по длительности и частоте. */
  frame_count: number;
  width: number;
  height: number;
  rate: [number, number];
  progress: ClipProgress | null;
  /** Что можно выбрать и что выбрано сейчас. */
  qualities: ClipQuality[];
  default_quality: string;
  quality: string;
  fps: number | null;
  file_name: string;
}

/** Ролик ещё готовится. Это не ошибка: тяжёлую работу делает воркер, и пока
 *  он не дошёл до конца, показывать нечего — но есть что сказать. */
export interface ClipPreparing {
  status: "preparing";
  stage: string;
  processed?: number;
  total?: number;
  retry_after_ms: number;
}

export type ClipAnswer = ClipManifest | ClipPreparing;

export async function fetchClip(
  taskId: string,
  videoId: string,
  quality?: string,
  signal?: AbortSignal
): Promise<ClipAnswer> {
  const q = quality ? `?q=${encodeURIComponent(quality)}` : "";
  return asJson(
    await fetch(`/api/tasks/${taskId}/videos/${videoId}/clip${q}`, { signal })
  );
}

export function tableUrl(taskId: string, videoId: string, quality: string): string {
  return `/api/tasks/${taskId}/videos/${videoId}/table?q=${encodeURIComponent(quality)}`;
}

/** Адрес отрезка: байты просят заголовком Range, метка — чтобы не взять чужие из кэша. */
export function sourceUrl(taskId: string, videoId: string, quality: string, tag: string): string {
  return `/api/tasks/${taskId}/videos/${videoId}/source?q=${encodeURIComponent(quality)}&v=${encodeURIComponent(tag)}`;
}

/** Положение объекта, заданное рукой. Между ключевыми кадрами считается. */
export interface TrackKey {
  frame_no: number;
  geometry: { x: number; y: number; w: number; h: number };
  source: string;
  cleared_frame?: boolean;
}

export interface VideoTrack {
  id: string;
  class_index: number | null;
  start_frame: number;
  end_frame: number | null;
  interpolate: boolean;
  export_step: number;
  label: string | null;
  /** Отрезки [от, до), где объект заслонён: он есть, но в разметку не идёт. */
  hidden_ranges: [number, number][];
  keys: TrackKey[];
}

/** Одиночная разметка кадра ролика: рамка или контур.
 *
 * `geometry` — как лежит в базе, `shape` — та же фигура в общем виде, которым
 * говорят все экраны: `x/y/w/h` заполнены всегда, а `kind` и `parts` отличают
 * контур. Рисуют и отправляют обратно именно `shape`. */
export interface VideoSingleBox {
  id: string;
  frame_no: number;
  class_index: number | null;
  geometry: Record<string, unknown>;
  shape?: {
    kind?: "bbox" | "polygon";
    x: number; y: number; w: number; h: number;
    parts?: [number, number][][];
  };
  source: string;
  /** Рамка агента ждёт проверки. */
  pending?: boolean;
  conf?: number | null;
  agent?: BoxAgent | null;
  reviewer?: string | null;
}

export interface VideoAnnotations {
  video: {
    id: string;
    file_name: string;
    mode: VideoMode;
    fps: number | null;
    duration_ms: number | null;
    frame_count: number | null;
    width: number | null;
    height: number | null;
  };
  tracks: VideoTrack[];
  singles: VideoSingleBox[];
  /** Кадры, уже уехавшие в проект: правка попадёт в то же изображение. */
  materialized: Record<string, string>;
  /** Кадры, помеченные фоновыми: объектов на них нет. Пометка на занятом
   *  кадре остаётся в списке, но в датасет такой кадр уйдёт размеченным. */
  empty_frames: number[];
  editable: boolean;
}

export async function getVideoAnnotations(
  taskId: string,
  videoId: string
): Promise<VideoAnnotations> {
  return asJson(await fetch(`/api/tasks/${taskId}/videos/${videoId}/annotations`));
}

/** Каркас разметки ролика: всё, кроме одиночных фигур. `marks` — [кадр, рамок, из них на проверке,
 *  классы рамок на проверке]: по ним редактор режет ролик на куски, сразу знает кадры на проверке
 *  и гасит фильтром классов риски «Агента» ещё до прихода кусков. */
export type VideoSkeleton = Omit<VideoAnnotations, "singles"> & { marks: [number, number, number, number[]?][] };

export async function getVideoSkeleton(taskId: string, videoId: string): Promise<VideoSkeleton> {
  return asJson(await fetch(`/api/tasks/${taskId}/videos/${videoId}/annotations?singles=0`));
}

/** Одиночные фигуры ролика на кадрах [from, to) и версии этих кадров (у кадра без фигур версии нет). */
export async function getVideoSingles(taskId: string, videoId: string, from: number, to: number):
  Promise<{ singles: VideoSingleBox[]; revs: Record<string, string> }> {
  const url = `/api/tasks/${taskId}/videos/${videoId}/annotations/singles?from=${from}&to=${to}`;
  return asJson(await fetch(url));
}

export async function createTrack(
  taskId: string,
  videoId: string,
  body: {
    class_index: number;
    frame_no: number;
    geometry: { x: number; y: number; w: number; h: number };
    interpolate?: boolean;
    export_step?: number;
    label?: string | null;
    source?: string;
  }
): Promise<VideoTrack> {
  return asJson(await post(`tasks/${taskId}/videos/${videoId}/tracks`, body));
}

export async function updateTrack(
  trackId: string,
  body: Partial<{
    class_index: number;
    interpolate: boolean;
    export_step: number;
    label: string | null;
    end_frame: number | null;
    hidden_ranges: [number, number][];
  }>
): Promise<VideoTrack> {
  return asJson(await patch(`video-tracks/${trackId}`, body));
}

export async function deleteTrack(trackId: string): Promise<void> {
  await asJson(await del(`video-tracks/${trackId}`));
}

export async function putTrackKey(
  trackId: string,
  frameNo: number,
  body: {
    geometry?: { x: number; y: number; w: number; h: number };
    source?: string;
    /** Расширить границы трека вместе с новым ключом, одной транзакцией. */
    extend?: boolean;
  }
): Promise<VideoTrack> {
  return asJson(await put(`video-tracks/${trackId}/keys/${frameNo}`, body));
}

/** Перенести ключ на другой кадр. Одной операцией: «удалить и поставить»
 *  оставляет трек без ключа между запросами. */
export async function moveTrackKey(
  trackId: string,
  frameNo: number,
  to: number
): Promise<VideoTrack> {
  return asJson(await patch(`video-tracks/${trackId}/keys/${frameNo}`, { to }));
}

export async function deleteTrackKey(
  trackId: string,
  frameNo: number
): Promise<VideoTrack> {
  return asJson(await del(`video-tracks/${trackId}/keys/${frameNo}`));
}

/** Скрыть отрезок `[от, до)`: объект есть, но его не видно.
 *
 *  Одной ручкой, а не четырьмя запросами: жест один, и сервер ставит ключи на
 *  краях, снимает ключи внутри, раздвигает границы трека и пишет отрезок в
 *  одной транзакции. Геометрию краевых ключей считает он же — чтобы его расчёт
 *  и наш `trackMath` не разъехались. */
export async function hideTrackSpan(
  trackId: string,
  from: number,
  to: number
): Promise<VideoTrack> {
  return asJson(await post(`video-tracks/${trackId}/hide`, { from, to }));
}

/** Фигура кадра ролика на проводе. Ключ запроса остался «boxes», а под ним
 *  теперь обе формы: одиночную разметку кадра размечают и рамкой, и контуром.
 *  Трек — только рамка, у него своя ручка. */
export interface SingleWire {
  /** Номер рамки с сервера — по нему сохраняется её авторство. */
  id?: string;
  class_index: number;
  x: number;
  y: number;
  w: number;
  h: number;
  kind?: "bbox" | "polygon";
  parts?: [number, number][][];
  /** Новая фигура полуавтомата — «model»; у прежних авторство сверяет сервер по id. */
  source?: "human" | "model";
  /** false снимает проверку с рамки агента; поставить её клиент не может — кроме записи-отмены. */
  pending?: boolean;
}

export async function saveFrameBoxes(
  taskId: string,
  videoId: string,
  frameNo: number,
  boxes: SingleWire[],
  /** Версия кадра, которую видели: запись поверх чужой правки получит 409 «stale» со свежими фигурами. */
  rev?: string | null,
  /** Ctrl+Z: сервер вернёт стёртое и изменённое своей записью прежней версией — агентовой, «на проверке». */
  undo?: boolean,
  clearTracks?: VideoTrack[]
): Promise<{ saved: number; rev: string | null }> {
  return asJson(
    await put(`tasks/${taskId}/videos/${videoId}/frames/${frameNo}/boxes`,
      { boxes, ...(rev === undefined ? {} : { rev }), ...(undo ? { undo: true } : {}),
        ...(clearTracks ? { clear_tracks: true, track_versions: clearTracks.map((t) => ({
          id: t.id, start_frame: t.start_frame, end_frame: t.end_frame, interpolate: t.interpolate,
          hidden_ranges: t.hidden_ranges, keys: t.keys.map((k) => ({ frame_no: k.frame_no, geometry: k.geometry })),
        })) } : {}) })
  );
}

/** «В разметку»: находки разведки на кадре — проверенными одиночными рамками.
 *  `i` — номер находки на кадре; `class_index` — для класса агента без сопоставления. */
export async function takeScout(
  taskId: string,
  videoId: string,
  frameNo: number,
  items: { i: number; class_index?: number }[]
): Promise<{ singles: VideoSingleBox[] }> {
  return asJson(await post(`tasks/${taskId}/videos/${videoId}/scout/take`, { frame_no: frameNo, items }));
}

export interface MaterializePreview {
  /** Кадров уйдёт с непроверенной разметкой агента. */
  unchecked?: number;
  frames: number;
  boxes: number;
  /** Сколько из `frames` уйдёт фоновыми примерами. */
  empty: number;
  new_frames: number;
  updated_frames: number;
  first_frames: number[];
  error?: string;
}

/** Где чистить: блоки кадров (как у прогона агента) и размечаемые ролики. */
export interface AgentClearScope { sources?: string[]; videos?: string[] }

export interface AgentRejectRange { from_frame: number; to_frame: number; agent_id?: string }
export interface AgentRejectPreview {
  boxes: number;
  frames: number;
  agents: { id: string; name: string; boxes: number }[];
}

export async function rejectVideoAgentRange(taskId: string, videoId: string, range: AgentRejectRange, dry = false): Promise<AgentRejectPreview> {
  return asJson(await post(`tasks/${taskId}/videos/${videoId}/agent-reject`, { ...range, dry }));
}

/** «Очистить непроверенное агентов»; `dry` — только счёт тем же отбором, для окна подтверждения. */
export async function clearAgentUnchecked(
  taskId: string,
  scope: AgentClearScope,
  dry = false
): Promise<{ boxes: number; frames: number }> {
  return asJson(await post(`tasks/${taskId}/agent-clear`, { ...scope, dry }));
}

/** Пометить кадр фоновым. Занятый кадр сервер отклонит: «фоновый» и «на нём
 *  объект» — противоречие, и разрешать его при выгрузке значило бы решать за
 *  человека. Возвращает список пометок целиком. */
export async function markEmptyFrame(
  taskId: string,
  videoId: string,
  frameNo: number
): Promise<{ empty_frames: number[] }> {
  return asJson(await put(`tasks/${taskId}/videos/${videoId}/empty-frames/${frameNo}`, {}));
}

export async function unmarkEmptyFrame(
  taskId: string,
  videoId: string,
  frameNo: number
): Promise<{ empty_frames: number[] }> {
  return asJson(await del(`tasks/${taskId}/videos/${videoId}/empty-frames/${frameNo}`));
}

export async function previewMaterialize(
  taskId: string,
  videoId: string
): Promise<MaterializePreview> {
  return asJson(
    await post(`tasks/${taskId}/videos/${videoId}/materialize/preview`, {})
  );
}

// --- полуавтоматическая разметка ---
// Диалога у воркера нет: весь набор точек уходит на каждый клик. Поэтому
// перезапуск процесса на сервере не теряет начатое выделение.

export interface AutoPoint {
  x: number;
  y: number;
  /** 1 — объект здесь, 0 — этого участка в объекте нет. */
  label: number;
}

export interface AutoRefine {
  detail?: "auto" | "object" | "part" | "subpart";
  score_min?: number;
  min_area?: number;
  fill_holes?: boolean;
  polygon_points?: number;
}

export interface AutoShape {
  type: string;
  box: { x: number; y: number; w: number; h: number };
  /** Все куски маски: объект бывает разорван стойкой на несколько областей. */
  polygons?: [number, number][][];
  score: number;
}

/** Сессия полуавтомата в проекте: сервер пускает только редактора проекта,
 *  а модель и устройство выбирает сам. */
export async function openAutoSession(
  project: string,
  model = "sam2"
): Promise<{ session_id: string; model: string; info: Record<string, unknown> }> {
  return asJson(await post("auto/sessions", { model, project }));
}

export async function closeAutoSession(sessionId: string): Promise<void> {
  await fetch(`/api/auto/sessions/${sessionId}`, { method: "DELETE", keepalive: true });
}

/** Какой кадр греем и по какому предсказываем. Изображение адресуется своим
 *  id, кадр размечаемого видео — роликом и номером: изображения для него ещё
 *  не существует, оно появится только при сдаче таски. */
export type AutoFrameRef =
  | { image_id: string }
  | { video_id: string; frame_no: number };

/** Одна строка на кадр — по ней клиент отличает «это тот же кадр». */
export function autoFrameKey(ref: AutoFrameRef | null): string | null {
  if (!ref) return null;
  return "image_id" in ref ? ref.image_id : `v:${ref.video_id}:${ref.frame_no}`;
}

export async function warmAutoFrame(sessionId: string, ref: AutoFrameRef): Promise<void> {
  await asJson(await post(`auto/sessions/${sessionId}/warm`, ref));
}

/** В каких пикселях считает клиент. Для изображения это сам файл, для кадра
 *  видео — размеры ролика: канва редактора рисует в них, а показывать может
 *  ступень качества, которая мельче. Пространство объявляется, иначе сервер
 *  примет чужие координаты за свои. */
export interface AutoSpace {
  w: number;
  h: number;
}

export async function autoPredict(
  sessionId: string,
  ref: AutoFrameRef,
  prompts: { points?: AutoPoint[]; box?: { x: number; y: number; w: number; h: number } },
  refine: AutoRefine,
  space?: AutoSpace | null
): Promise<{ shapes: AutoShape[]; reason?: string }> {
  return asJson(
    await post(`auto/sessions/${sessionId}/predict`, {
      ...ref,
      prompts,
      want: ["box", "polygon"],
      refine,
      space: space || undefined,
    })
  );
}

/** Ключ запроса остался «boxes»: он давно в клиенте, в тестах и в сервере, а
 *  под ним теперь идут обе фигуры. Что именно послали, говорит `kind`. */
export async function saveAnnotations(
  imageId: string,
  boxes: {
    /** Номер рамки из базы: по нему сервер сохраняет автора нетронутой. */
    id?: string;
    class_index: number;
    x: number; y: number; w: number; h: number;
    kind?: "bbox" | "polygon";
    parts?: [number, number][][];
    source?: "human" | "model";
    /** false снимает проверку с рамки агента («Подтвердить кадр»); поставить её клиент не может. */
    pending?: boolean;
  }[],
  /** Версия, которую видел клиент; без неё сервер не сверяет. */
  rev?: number,
  /** Ctrl+Z: сервер вернёт стёртое и изменённое своей записью прежней версией — агентовой, «на проверке». */
  undo?: boolean
): Promise<{
  saved: number; clamped: number; task_status: string; rev: number;
  agent_empty?: boolean; my_edited_at?: string | null;
  /** id и автор каждой присланной фигуры по порядку, null — отброшена. */
  shapes?: SavedShape[];
}> {
  return asJson(
    await fetch(`/api/images/${imageId}/annotations`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ boxes, rev, ...(undo ? { undo: true } : {}) }),
    })
  );
}

export async function setImageTaskStatus(
  imageId: string,
  status: ImageTaskStatus,
  reviewEmpty = false
): Promise<{ task_status: ImageTaskStatus; counts: TaskCounts; rev?: number; agent_empty?: boolean; my_edited_at?: string | null }> {
  return asJson(
    await fetch(`/api/images/${imageId}/task-status`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status, ...(reviewEmpty ? { review_empty: true } : {}) }),
    })
  );
}

// В живой таске удаление мягкое: ответ говорит, кадр помечен или стёрт совсем.
export async function deleteImage(
  imageId: string
): Promise<{ ok: boolean; soft: boolean; counts?: TaskCounts }> {
  return asJson(await fetch(`/api/images/${imageId}`, { method: "DELETE" }));
}

export interface TaskEventItem {
  id: string;
  kind: string;
  payload: Record<string, unknown>;
  created_at: string;
  user: string | null;
}

export async function getTaskEvents(id: string): Promise<TaskEventItem[]> {
  const { events } = await asJson<{ events: TaskEventItem[] }>(
    await fetch(`/api/tasks/${id}/events`)
  );
  return events;
}

export function imageThumbUrl(id: string): string {
  return `/api/images/${id}/thumb`;
}

// Промежуточный размер для просмотра: ~150 КБ против 670 КБ оригинала.
export function imagePreviewUrl(id: string): string {
  return `/api/images/${id}/preview`;
}

export function imageFileUrl(id: string): string {
  return `/api/images/${id}/file`;
}

// --- экспорт проекта ---
// Номера классов в выгрузке свои (0..N-1): номера проекта разрежены, а YOLO
// требует сплошной ряд. Соответствие лежит в classes.json внутри архива.

/** Как делить: как в проекте, случайно, случайно с учётом классов, по группам похожих кадров. */
export type ExportSplit = "keep" | "random" | "balanced" | "smart";

export interface ExportOptions {
  datasets: string[];
  classes: string[];
  /** Сужение по тагам, «любой из». Пусто — берём всё. */
  tags?: string[];
  /** keep — брать images.split; остальные — поделить заново тем же способом, что мастер набора. */
  split_mode: ExportSplit;
  val_ratio: number;
  format?: string;
  ann_type?: string;
}

export interface ExportClassRow {
  export_id: number;
  class_index: number;
  name: string;
  train: number;
  val: number;
  test: number;
  annotations: number;
}

/** Из чего состоит фон: помечен «пусто», не размечен, размечен только другими классами. */
export interface BackgroundParts {
  marked: number;
  bare: number;
  other: number;
}

/** «помечены «пусто» 5, без разметки 3, только другие классы 51» — без нулевых частей. */
export function backgroundWords(p: BackgroundParts | undefined): string {
  if (!p) return "";
  return [
    p.marked ? `помечены «пусто» ${p.marked}` : "",
    p.bare ? `не размечены ${p.bare}` : "",
    p.other ? `размечены только другими классами ${p.other}` : "",
  ].filter(Boolean).join(", ");
}

export interface ExportPreview {
  classes: ExportClassRow[];
  images: number;
  annotations: number;
  /** Кадры «пусто»: уходят с пустым .txt как фоновые примеры. */
  empty: number;
  /** Разметка выбранных классов есть, но не того рода — не идут. */
  dropped: number;
  /** Объектов не того рода: боксы при выгрузке сегментации. Отдельно от
   *  `dropped` — эти два человек чинит по-разному. */
  wrong_kind: number;
  /** Отсеяно фильтром по тагам. «Выбрал „ночь“ и получил 12 кадров» без
   *  этого числа читается как поломка, а не как отбор. */
  no_tag: number;
  ann_type: "bbox" | "polygon";
  split_mode?: ExportSplit;
  /** Только у умного деления: сколько кадров с признаками и идёт ли счёт. */
  embeddings?: {
    ready: number;
    total: number;
    missing: number;
    job: { id: string; stage: string | null; stage_text: string | null; processed: number; total: number } | null;
    failure: { error: string | null; at: string | null } | null;
  } | null;
  /** Кадры без разметки: идут в выгрузку фоном, с пустым файлом. */
  background: number;
  background_parts: BackgroundParts;
  splits: Record<string, number>;
  val_ratio: number;
  warnings: string[];
}

export interface ExportResult {
  job_id: string;
  file_name: string;
  size_bytes: number;
  images: number;
  annotations: number;
  splits: Record<string, number>;
  classes: number;
}

export async function previewExport(
  code: string,
  opts: ExportOptions
): Promise<ExportPreview> {
  return asJson(await post(`projects/${encodeURIComponent(code)}/export/preview`, opts));
}

export async function startExport(
  code: string,
  opts: ExportOptions
): Promise<{ job_id: string }> {
  return asJson(await post(`projects/${encodeURIComponent(code)}/export`, opts));
}

export function exportDownloadUrl(code: string, jobId: string): string {
  return `/api/projects/${encodeURIComponent(code)}/export/${jobId}/download`;
}
