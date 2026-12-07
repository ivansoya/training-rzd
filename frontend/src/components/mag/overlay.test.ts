import { describe, expect, it } from "vitest";
import {
  HIT,
  SIDE_MIN,
  VERTEX_EDGE,
  sideBand,
  diamond,
  factors,
  showVertices,
  toImageDistance,
  toScreen,
  type Rect,
} from "./overlay";

/** Кадр 1000×500, вписанный на экран как 500×250 — то есть вдвое мельче. */
const half: Rect = { l: 100, t: 50, w: 500, h: 250 };
/** Тот же кадр, приближенный вчетверо от исходного размера. */
const zoomed: Rect = { l: -300, t: -200, w: 4000, h: 2000 };

describe("кадр и экран", () => {
  it("переводит точку кадра в точку экрана", () => {
    expect(toScreen(0, 0, 1000, 500, half)).toEqual([100, 50]);
    expect(toScreen(1000, 500, 1000, 500, half)).toEqual([600, 300]);
    expect(toScreen(500, 250, 1000, 500, half)).toEqual([350, 175]);
  });

  it("считает коэффициенты по обеим осям", () => {
    expect(factors(1000, 500, half)).toEqual([0.5, 0.5]);
    expect(factors(1000, 500, zoomed)).toEqual([4, 4]);
  });

  it("переводит экранное расстояние в пиксели кадра", () => {
    // На отдалении вдвое десять экранных пикселей — это двадцать кадровых.
    expect(toImageDistance(10, 1000, 500, half)).toBe(20);
    // На приближении вчетверо — два с половиной.
    expect(toImageDistance(10, 1000, 500, zoomed)).toBe(2.5);
  });

  it("берёт меньший коэффициент, чтобы зона не сузилась ни по одной оси", () => {
    const squished: Rect = { l: 0, t: 0, w: 1000, h: 250 };
    expect(toImageDistance(10, 1000, 500, squished)).toBe(20);
  });
});

describe("полоса стороны бокса", () => {
  it("у крупного — полная зона попадания", () => {
    expect(sideBand(300, 200)).toBe(HIT);
    expect(sideBand(30, 30)).toBe(HIT);
  });

  it("у мелкого уже: середина остаётся, чтобы бокс переносить", () => {
    expect(sideBand(18, 18)).toBe(6);
    // Плашка 300×20: по меньшей стороне, иначе полосы верха и низа сошлись бы.
    expect(sideBand(300, 20)).toBeCloseTo(20 / 3);
  });

  it("не тоньше SIDE_MIN — стороны тянутся на любом зуме", () => {
    expect(sideBand(6, 6)).toBe(SIDE_MIN);
    expect(sideBand(1, 1)).toBe(SIDE_MIN);
  });
});

describe("вершины контура", () => {
  const rect: Rect = { l: 0, t: 0, w: 1000, h: 1000 };
  const big: [number, number][][] = [[[0, 0], [100, 0], [100, 100], [0, 100]]];
  const tiny: [number, number][][] = [[[0, 0], [5, 0], [5, 5], [0, 5]]];

  it("на длинных рёбрах показываются", () => {
    expect(showVertices(big, 1000, 1000, rect)).toBe(true);
  });

  it("на коротких — нет, иначе точки сливаются в ободок", () => {
    expect(showVertices(tiny, 1000, 1000, rect)).toBe(false);
  });

  it("порог меряется на экране, а не в кадре", () => {
    // Тот же мелкий контур, приближенный вдесятеро, правится прекрасно.
    const near: Rect = { l: 0, t: 0, w: 10000, h: 10000 };
    expect(showVertices(tiny, 1000, 1000, near)).toBe(true);
  });

  it("ровно на пороге показываются", () => {
    const edge: [number, number][][] = [
      [[0, 0], [VERTEX_EDGE, 0], [VERTEX_EDGE, VERTEX_EDGE], [0, VERTEX_EDGE]],
    ];
    expect(showVertices(edge, 1000, 1000, rect)).toBe(true);
  });

  it("на пустом объекте вершин нет", () => {
    expect(showVertices([], 1000, 1000, rect)).toBe(false);
  });
});

describe("ромб вершины", () => {
  it("замкнут и стоит вокруг своей точки", () => {
    expect(diamond(50, 40, 4)).toBe("M50 36L54 40L50 44L46 40Z");
  });
});
