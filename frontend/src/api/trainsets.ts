// Обучающие наборы: предпросмотр по шагам мастера и сама сборка.

import { del, get, post } from "./http";
import type { BackgroundParts } from "../auth/api";

export type SplitMode = "manual" | "random" | "balanced" | "smart";
export type AnnKind = "bbox" | "polygon";

/** Половина, за которой закреплён датасет целиком. */
export type DatasetPart = "train" | "val";

export interface SetSpec {
  datasets: string[];
  /**
   * Датасеты, закреплённые за половиной целиком. Датасета здесь нет — значит
   * он общий, и его кадры делятся наравне со всеми. В режиме «Вручную»
   * закрепление не действует: там половину задаёт сам кадр.
   */
  dataset_parts?: Record<string, DatasetPart>;
  classes: string[];
  ann_type: AnnKind;
  split_mode: SplitMode;
  val_ratio: number;
  seed?: number;
  min_visibility?: number;
  /** Строки сборки: что кладём в конвейер и через что пропускаем. */
  feeds?: FeedRow[];
}

/** Что вливается в источник: своя половина целиком или кадры с тагами. */
export type FeedKind = "train" | "val" | "tags";

export interface FeedBinding {
  /** Номер узла «Источник» в графе. Пусто у строки «без графа». */
  source_node: string;
  feed: FeedKind;
  /** Таги для feed="tags": берём кадр с ЛЮБЫМ из них. */
  tag_ids: string[];
}

/**
 * Строка сборки: «что кладём → через что пропускаем».
 *
 * До 13.09.2026 набор знал ровно два графа, по одному на половину. Теперь на
 * половину вешают несколько строк, и у графа бывает несколько «Источников» —
 * привязка на каждый. Строка без графа — пустой конвейер: кадры ложатся в
 * набор как есть, жёсткой ссылкой.
 */
export interface FeedRow {
  part: "train" | "val";
  position: number;
  graph_version_id: string | null;
  bindings: FeedBinding[];
  /** Имя графа рядом со строкой — приходит с сервера, на запись не идёт. */
  graph?: { id: string; name: string; version: number; version_id: string } | null;
}

/** Сколько кадров возьмёт одна привязка и во сколько образцов превратит. */
export interface FeedPreview {
  part: "train" | "val";
  position: number;
  source_node: string | null;
  source_name: string;
  feed: FeedKind;
  images: number;
  samples: number;
}

export interface ClassRow {
  export_id: number;
  name: string;
  train: number;
  val: number;
  annotations: number;
}

export interface Preview {
  images: number;
  train: number;
  val: number;
  val_ratio: number;
  /** Разметка выбранных классов есть, но не того рода — в набор не идут. */
  dropped: number;
  /** Кадры без разметки: идут в набор фоном, с пустым файлом. */
  background: number;
  no_size: number;
  wrong_kind: number;
  /** Рамок и контуров у выбранных классов — для карточек «Вид разметки». У сервера до 29.11.2026 нет. */
  kinds?: { bbox: number; polygon: number };
  /** Отсеяно фильтром по тагам на шаге отбора. */
  no_tag: number;
  /** Числа по строкам сборки и общий итог в образцах. */
  feeds: FeedPreview[];
  samples: number;
  classes: ClassRow[];
  groups: number | null;
  /** Куда легли кадры-фон: они делятся вместе со всеми, и это тоже итог. */
  background_split: { train: number; val: number };
  background_parts?: BackgroundParts;
  /** Сколько миллисекунд считалось деление — для подписи, пока ждём. */
  split_ms: number;
  embeddings: {
    ready: number;
    total: number;
    missing: number;
    job: JobRow | null;
    // Последний отказ счёта, пока признаков всё ещё не хватает.
    failure: { error: string | null; at: string | null } | null;
  } | null;
  warnings: string[];
}

export interface JobRow {
  id: string;
  kind: string;
  status: string;
  processed: number;
  total: number;
  stage: string | null;
  stage_text: string | null;
  target_id?: string;
}

export interface TrainSet {
  id: string;
  name: string;
  kind: AnnKind;
  /** «deleting» ставится сервером до начала уборки: строка честно висит в
   *  списке, пока воркер убирает файлы, и пропадает вместе с записью. */
  status: "draft" | "queued" | "building" | "ready" | "error" | "deleting";
  split_mode: SplitMode;
  val_ratio: number;
  seed: number;
  counts: {
    samples: number;
    train: number;
    val: number;
    annotations: number;
    /** Кадров-фона (без разметки). У наборов до 08.09.2026 поля нет. */
    background?: number;
    /** Образцов, записанных файлом, а не ссылкой. У старых наборов поля нет. */
    written?: number;
    source_images: number;
    classes: number;
    warnings: number;
  } | null;
  size_bytes: number;
  hardlinked_bytes: number;
  /** Первый граф обучающей половины — для строки в списке наборов. */
  graph: { id: string; name: string; version: number; version_id: string } | null;
  /** Все строки сборки набора, как их утвердили в мастере. */
  feeds: FeedRow[];
  built_at: string | null;
  created_at: string;
  error: string | null;
  job: JobRow | null;
  /** Кто собрал. */
  author: string | null;
  /** Настройки мастера, с которыми собран набор: «Собрать похожий». */
  spec: Partial<SetSpec>;
  /** Может ли этот участник удалить набор: автор или админ. */
  can_manage: boolean;
  /** Что насчитала сборка — только в ответе одного набора. У старых наборов null. */
  built?: Built | null;
}

/** Числа сборки по одной строке и одному источнику. */
export interface BuiltFeed {
  part: "train" | "val";
  position: number;
  source_node: string | null;
  source_name: string | null;
  feed: FeedKind;
  images: number;
  samples: number;
}

export interface Built {
  /** Сколько кадров проекта легло в каждую половину. */
  split: { train: number; val: number } | null;
  feeds: BuiltFeed[];
}

/** Размеры объектов собранного набора — для порога мелких объектов в окне запуска обучения.
 *  `hist` — меньшие стороны объектов в долях длинной стороны кадра на log2-шкале:
 *  ступень k — доли от 2^(k/steps − octaves) до следующей (dataprep_svc/samples.py). */
export interface SetSizes {
  octaves: number;
  steps: number;
  /** Размеры образцов, самые частые первыми. */
  frames: { w: number; h: number; frames: number }[];
  classes: { export_id: number; name: string; color: string; hist: number[] }[];
}

export const setSizes = (code: string, id: string) =>
  get<SetSizes>(`projects/${code}/trainsets/${id}/sizes`);

/** `compare_to` — набор-образец: сервер скажет, сколько общих кадров сменили половину. */
export const preview = (code: string, spec: Partial<SetSpec> & { compare_to?: string }) =>
  post<Preview>(`projects/${code}/trainsets/preview`, spec);

// Признаки считает видеокарта, а заказывает их подготовка данных. Мастер
// показывает полосу и не даёт собирать, пока счёт не кончился.
export const startEmbed = (
  code: string,
  spec: Partial<SetSpec> & { force?: boolean }
) =>
  post<{ ok: boolean; missing: number; job_id?: string }>(
    `projects/${code}/trainsets/embed`,
    spec
  );

export const listSets = (code: string) =>
  get<{ sets: TrainSet[]; role: string }>(`projects/${code}/trainsets`);

export const createSet = (
  code: string,
  spec: Partial<SetSpec> & { name: string }
) => post<TrainSet>(`projects/${code}/trainsets`, spec);

export const getSet = (code: string, id: string) =>
  get<TrainSet>(`projects/${code}/trainsets/${id}`);

// Ответ — тот же набор, уже в состоянии «deleting»: удаление идёт на
// сервере, строка пропадёт из списка, когда уборка закончится.
export const deleteSet = (code: string, id: string) =>
  del<TrainSet>(`projects/${code}/trainsets/${id}`);

export const listJobs = (code: string) =>
  get<{ jobs: JobRow[] }>(`projects/${code}/dataprep/jobs`);


// --------------------------------------------------------------------------- #
// Просмотр собранного набора
// --------------------------------------------------------------------------- #
export interface SetClass {
  export_id: number;
  name: string;
  color: string;
  train: number;
  val: number;
  annotations: number;
}

export interface Sample {
  file: string;
  name: string;
  split: string;
  objects: number;
  image_id: string;
  /** Имя исходного кадра в проекте. null — кадр из проекта удалён. */
  source_name?: string | null;
  /** Размер образца в пикселях. `null` — файл не прочитался. */
  width: number | null;
  height: number | null;
  hardlink: boolean;
  /** Путь образца по графу: пусто у кадра, прошедшего мимо аугментаций. */
  sid: string;
  ops: string[];
  boxes: import("../auth/api").Box[];
}

/** Сколько образцов по половинам и сколько оригиналов и копий графа. */
export interface SamplesTally {
  train: number;
  val: number;
  orig: number;
  copy: number;
  empty: number;
}

export interface SamplesPage {
  set: TrainSet;
  classes: SetClass[];
  warnings: string[];
  total: number;
  tally?: SamplesTally;
  built?: Built | null;
  matched: number;
  samples: Sample[];
  role: string;
}

export interface SamplesQuery {
  split?: string;
  classes?: number[];
  empty?: boolean;
  /** Только образцы как есть или только копии, прошедшие через граф. */
  kind?: "orig" | "copy";
  limit?: number;
  offset?: number;
}

export const samples = (code: string, setId: string, q: SamplesQuery = {}) => {
  const p = new URLSearchParams();
  if (q.split) p.set("split", q.split);
  if (q.classes?.length) p.set("classes", q.classes.join(","));
  if (q.empty) p.set("empty", "1");
  if (q.kind) p.set("kind", q.kind);
  if (q.limit) p.set("limit", String(q.limit));
  if (q.offset) p.set("offset", String(q.offset));
  const suffix = p.toString();
  return get<SamplesPage>(
    `projects/${code}/trainsets/${setId}/samples${suffix ? `?${suffix}` : ""}`
  );
};

/** Файл из папки набора. Путь тот же, что в манифесте. */
export const sampleUrl = (code: string, setId: string, path: string) =>
  `/api/projects/${encodeURIComponent(code)}/trainsets/${setId}/file?path=${encodeURIComponent(path)}`;

/** Превью файла набора для плитки — 320 px вместо образца в полный размер камеры. */
export const sampleThumbUrl = (code: string, setId: string, path: string) =>
  `${sampleUrl(code, setId, path)}&thumb=1`;
