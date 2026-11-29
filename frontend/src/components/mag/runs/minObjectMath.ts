// Порог мелких объектов окна запуска: уровни и счёт, сколько объектов уйдёт.
// Пиксели — на входе модели: кадр приводится к imgsz по длинной стороне, как в загрузчике
// обучения (training_svc/min_objects.py). Меряется меньшая сторона объекта.

import type { SetSizes } from "../../../api/trainsets";

export interface Level { px: number; name: string; tone: string; note: string }

/** Уровни (калькулятор пользователя, 29.11.2026). Объект «уровня N» — меньшая сторона от N px до следующего. */
export const LEVELS: Level[] = [
  { px: 4, name: "Практически нераспознаваемый", tone: "mo-lv1", note: "полъячейки P3 — модель его не видит" },
  { px: 8, name: "Критически малый", tone: "mo-lv2", note: "одна ячейка P3 (шаг 8 px)" },
  { px: 16, name: "Минимально допустимый", tone: "mo-lv3", note: "2 × 2 ячейки P3" },
  { px: 24, name: "Приемлемый", tone: "mo-lv4", note: "3 × 3 ячейки P3" },
  { px: 32, name: "Рекомендуемый", tone: "mo-lv5", note: "4 × 4 ячейки P3" },
  { px: 64, name: "Предпочтительный", tone: "mo-lv6", note: "8 × 8 ячеек P3" },
];

/** Уровень объекта размером `px`; null — меньше самого нижнего. */
export function levelOf(px: number): Level | null {
  let got: Level | null = null;
  for (const l of LEVELS) if (px >= l.px) got = l;
  return got;
}

/** «16–23 px», у верхнего — «от 64 px». */
export function bandOf(level: Level): string {
  const next = LEVELS[LEVELS.indexOf(level) + 1];
  return next ? `${level.px}–${next.px - 1} px` : `от ${level.px} px`;
}

export const exactLevel = (px: number) => LEVELS.find((l) => l.px === px) ?? null;

/** Что приложение пишет про введённый размер. */
export function levelWords(px: number): { level: Level | null; text: string } {
  if (px <= 0) return { level: null, text: "Ничего не отбрасывается — кроме того, что ultralytics и так убирает: объекты меньше 2 px." };
  const level = levelOf(px);
  if (!level) return { level: null, text: `${px} px — меньше нижнего уровня (4 px). Уйдут только совсем точечные объекты.` };
  return { level, text: `${px} px — уровень «${level.name}», ${bandOf(level)}: ${level.note}.` };
}

export interface FrameSize { w: number; h: number; frames: number }

/** Кадр после приведения к imgsz по длинной стороне. */
export function scaled(imgsz: number, f: FrameSize): [number, number] {
  const k = imgsz / Math.max(f.w, f.h);
  return [Math.round(f.w * k), Math.round(f.h * k)];
}

/** Порог в пикселях исходного кадра: столько надо, чтобы после уменьшения осталось `px`. */
export function sourcePx(px: number, imgsz: number, f: FrameSize): number {
  return Math.ceil((px * Math.max(f.w, f.h)) / imgsz);
}

/** Сколько объектов меньше доли `share` длинной стороны — по гистограмме сервера
 *  (dataprep_svc/samples.py: log2-шкала, `steps` ступеней на удвоение). Пограничная ступень — долей. */
export function below(hist: number[], share: number, scale: Pick<SetSizes, "octaves" | "steps">): number {
  if (share <= 0) return 0;
  const x = (Math.log2(share) + scale.octaves) * scale.steps;
  const k = Math.floor(x);
  let n = 0;
  for (let i = 0; i < Math.min(k, hist.length); i++) n += hist[i];
  if (k >= 0 && k < hist.length) n += hist[k] * (x - k);
  return Math.round(n);
}

export interface ClassLoss { name: string; color: string; n: number; lost: number; share: number }

/** Потери по классам при пороге `px` и входе `imgsz`, самые пострадавшие — первыми. Классы без объектов не показываются. */
export function losses(sizes: SetSizes, px: number, imgsz: number): ClassLoss[] {
  return sizes.classes
    .map((c) => {
      const n = c.hist.reduce((a, v) => a + v, 0);
      const lost = px > 0 ? Math.min(n, below(c.hist, px / imgsz, sizes)) : 0;
      return { name: c.name, color: c.color, n, lost, share: n ? lost / n : 0 };
    })
    .filter((c) => c.n > 0)
    .sort((a, b) => b.share - a.share || b.lost - a.lost);
}

/** Класс теряет столько, что модель его почти не выучит. */
export const HEAVY = 0.3;

/** Ближайший обычный размер входа, при котором самый пострадавший класс теряет меньше трети. */
export function betterImgsz(sizes: SetSizes, px: number, imgsz: number): { imgsz: number; share: number } | null {
  for (const s of [960, 1280, 1536]) {
    if (s <= imgsz) continue;
    const worst = losses(sizes, px, s)[0];
    if (!worst || worst.share < HEAVY) return { imgsz: s, share: worst?.share ?? 0 };
  }
  return null;
}

/** Ближайший уровень ниже порога, при котором самый пострадавший класс теряет меньше трети. */
export function lowerLevel(sizes: SetSizes, px: number, imgsz: number): { px: number; share: number } | null {
  for (const l of [...LEVELS].reverse()) {
    if (l.px >= px) continue;
    const worst = losses(sizes, l.px, imgsz)[0];
    if (!worst || worst.share < HEAVY) return { px: l.px, share: worst?.share ?? 0 };
  }
  return null;
}

export const pct = (x: number) => `${Math.round(x * 100)} %`;
