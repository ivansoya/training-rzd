import { describe, expect, it } from "vitest";
import type { SetSizes } from "../../../api/trainsets";
import { below, betterImgsz, levelOf, levelWords, losses, lowerLevel, scaled, sourcePx } from "./minObjectMath";

// Ступень сервера (dataprep_svc/samples.py: size_bin)
const OCTAVES = 13, STEPS = 16;
const bin = (share: number) => Math.min(Math.max(Math.floor((Math.log2(share) + OCTAVES) * STEPS), 0), OCTAVES * STEPS - 1);
function hist(sharesAt640: number[]): number[] {
  const out = new Array(OCTAVES * STEPS).fill(0);
  for (const px of sharesAt640) out[bin(px / 640)] += 1;
  return out;
}
const sizes = (classes: Record<string, number[]>): SetSizes => ({
  octaves: OCTAVES, steps: STEPS, frames: [{ w: 1920, h: 1080, frames: 10 }],
  classes: Object.entries(classes).map(([name, px], i) => ({ export_id: i, name, color: "#000", hist: hist(px) })),
});

describe("уровни", () => {
  it("свой размер подписывается уровнем", () => {
    expect(levelWords(12).text).toBe("12 px — уровень «Критически малый», 8–15 px: одна ячейка P3 (шаг 8 px).");
    expect(levelOf(16)?.name).toBe("Минимально допустимый");
    expect(levelOf(64)?.name).toBe("Предпочтительный");
    expect(levelOf(3)).toBeNull();
    expect(levelWords(0).level).toBeNull();
  });
  it("порог на исходном кадре и кадр после приведения", () => {
    expect(sourcePx(16, 640, { w: 1920, h: 1080, frames: 1 })).toBe(48);
    expect(sourcePx(16, 640, { w: 3040, h: 1368, frames: 1 })).toBe(76);
    expect(sourcePx(16, 960, { w: 1920, h: 1080, frames: 1 })).toBe(32);
    expect(scaled(640, { w: 1920, h: 1080, frames: 1 })).toEqual([640, 360]);
  });
});

describe("сколько уйдёт", () => {
  it("по гистограмме сервера: меньше порога — да, больше — нет", () => {
    const h = hist([10, 20, 100]);
    expect(below(h, 16 / 640, { octaves: OCTAVES, steps: STEPS })).toBe(1);
    expect(below(h, 200 / 640, { octaves: OCTAVES, steps: STEPS })).toBe(3);
    expect(below(h, 0, { octaves: OCTAVES, steps: STEPS })).toBe(0);
  });
  it("вход больше — объекты крупнее, уходит меньше", () => {
    const s = sizes({ Человек: [6, 10, 12, 14, 30, 40], Платформа: [200, 300], Пусто: [] });
    const at640 = losses(s, 16, 640);
    expect(at640.map((c) => c.name)).toEqual(["Человек", "Платформа"]);
    expect(at640[0]).toMatchObject({ n: 6, lost: 4 });
    expect(losses(s, 16, 960)[0].lost).toBe(2);
    expect(losses(s, 0, 640)[0].lost).toBe(0);
  });
  it("подсказки: поднять вход или опустить порог", () => {
    const s = sizes({ Жилет: [11, 12, 13, 13, 14, 40] });
    expect(betterImgsz(s, 16, 640)).toMatchObject({ imgsz: 960 });
    expect(lowerLevel(s, 16, 640)).toMatchObject({ px: 8, share: 0 });
    expect(betterImgsz(sizes({ Точка: [1, 1, 1] }), 16, 640)).toBeNull();
  });
});
