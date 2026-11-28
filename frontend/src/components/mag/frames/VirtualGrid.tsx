// Сетка плиток для длинных галерей: высота — за все ряды, в DOM только попавшие в окно.
// Общая у галереи кадров проекта и у образцов набора: без неё каждое «показать ещё»
// добавляло двести плиток, и страница вязла уже на второй тысяче.

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { GAP, gridLayout, visibleRows } from "./layout";

/** `count` ячеек плитками не уже `tile`; `cell(i)` рисует i-ю — с ключом. */
export function VirtualGrid({ count, tile, cell }: {
  count: number;
  tile: number;
  cell: (i: number) => ReactNode;
}) {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const [range, setRange] = useState<[number, number]>([0, 0]);

  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    setWidth(el.clientWidth);
    const ro = new ResizeObserver(() => setWidth(el.clientWidth));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const lay = gridLayout(width || 1, tile, GAP);
  const rows = Math.ceil(count / lay.cols);

  useEffect(() => {
    const el = box.current;
    if (!el || !width) return;
    let raf = 0;
    const measure = () => {
      raf = 0;
      const top = el.getBoundingClientRect().top;
      const next = visibleRows(top, window.innerHeight, lay.stride, rows);
      setRange((cur) => (cur[0] === next[0] && cur[1] === next[1] ? cur : next));
    };
    const onScroll = () => { if (!raf) raf = requestAnimationFrame(measure); };
    measure();
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", onScroll);
    return () => {
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", onScroll);
      if (raf) cancelAnimationFrame(raf);
    };
  }, [width, lay.stride, rows]);

  const [r0, r1] = range;
  const from = r0 * lay.cols;
  const to = Math.min(count, r1 * lay.cols);
  const height = rows ? rows * lay.stride - GAP : 0;

  return (
    <div ref={box} className="fr-grid-box" style={{ height }}>
      {width > 0 && (
        <div className="fr-grid" style={{
          transform: `translateY(${r0 * lay.stride}px)`,
          gridTemplateColumns: `repeat(${lay.cols}, minmax(0, 1fr))`,
          gridAutoRows: `${lay.rowH}px`,
          gap: GAP,
        }}>
          {Array.from({ length: Math.max(0, to - from) }, (_, k) => cell(from + k))}
        </div>
      )}
    </div>
  );
}
