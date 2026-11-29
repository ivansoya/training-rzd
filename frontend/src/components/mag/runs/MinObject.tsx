// «Мелкие объекты» окна запуска: порог уровнем или своим размером, что он значит на кадрах набора
// и сколько объектов каждого класса уйдёт. Порог — меньшая сторона объекта на входе модели.

import { useEffect, useRef, useState } from "react";
import type { CSSProperties } from "react";
import type { SetSizes } from "../../../api/trainsets";
import { Button, Check, Field, Icon, Input, Notice, Radio, Select, cx } from "../../../ui";
import { count, ru } from "../../ru";
import {
  HEAVY, LEVELS, bandOf, betterImgsz, exactLevel, levelWords, losses, lowerLevel, pct, scaled, sourcePx,
} from "./minObjectMath";
import type { Level } from "./minObjectMath";

export type MinMode = "paint" | "drop";

/** Цветная метка уровня порога. */
export function LevelTag({ px }: { px: number }) {
  const { level } = levelWords(px);
  if (px <= 0) return <span className="mo-lvl off">не отбрасывать</span>;
  return <span className={cx("mo-lvl", level?.tone ?? "mo-lv0")}><i />{level ? level.name : "ниже всех уровней"}</span>;
}

/** Шкала уровней на логарифмической оси; слева от порога — то, что уйдёт. Щелчок — порог по уровню. */
function LevelScale({ px, onPick }: { px: number; onPick: (px: number) => void }) {
  const lo = 1, hi = 7;
  const at = (v: number) => ((Math.log2(Math.min(128, Math.max(2, v))) - lo) / (hi - lo)) * 100;
  const bands: { from: number; to: number; level: Level | null }[] = [
    { from: 2, to: 4, level: null },
    ...LEVELS.map((l, i) => ({ from: l.px, to: LEVELS[i + 1]?.px ?? 128, level: l })),
  ];
  return (
    <div className="mo-scale" role="group" aria-label="Уровни размера объекта">
      <div className="mo-scale-bar">
        {bands.map((b) => (
          <button key={b.from} type="button" className={cx("mo-band", b.level?.tone ?? "mo-lv0", px > 0 && b.from < px && "gone")}
            style={{ left: `${at(b.from)}%`, width: `${at(b.to) - at(b.from)}%` } as CSSProperties}
            title={b.level ? `${b.level.name}: ${bandOf(b.level)}` : "Меньше 4 px"}
            aria-label={b.level ? `Порог «${b.level.name}», от ${b.level.px} px` : "Ниже всех уровней"}
            disabled={!b.level} onClick={() => b.level && onPick(b.level.px)} />
        ))}
        {px > 0 && <span className="mo-scale-mark" style={{ left: `${at(px)}%` }}><b>{px} px</b></span>}
      </div>
      <div className="mo-scale-ax">{LEVELS.map((l) => <span key={l.px} style={{ left: `${at(l.px)}%` }}>{l.px}</span>)}</div>
      <div className="mo-scale-leg"><span><i className="gone" />уйдут</span><span><i />останутся</span></div>
    </div>
  );
}

export default function MinObject({ px, onPx, mode, onMode, val, onVal, imgsz, onImgsz, sizes, sizesError }: {
  px: number;
  onPx: (px: number) => void;
  mode: MinMode;
  onMode: (m: MinMode) => void;
  val: boolean;
  onVal: (v: boolean) => void;
  imgsz: number;
  /** Подсказка «учить на 960 px» меняет размер входа. */
  onImgsz: (n: number) => void;
  sizes: SetSizes | null;
  sizesError: string | null;
}) {
  const [raw, setRaw] = useState(String(px));
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => { if (Number(raw) !== px) setRaw(String(px)); }, [px]); // eslint-disable-line react-hooks/exhaustive-deps

  const exact = exactLevel(px);
  const options = [
    { value: "0", label: "Не отбрасывать", hint: "только меньше 2 px, как убирает ultralytics" },
    ...LEVELS.map((l) => ({ value: String(l.px), label: l.name, hint: `оставлять от ${l.px} px${l.px === 16 ? " · по умолчанию" : ""}` })),
    { value: "own", label: "Свой размер", hint: exact || px === 0 ? "введите число в поле справа" : `${px} px` },
  ];
  const onSelect = (v: string) => {
    if (v === "own") { window.setTimeout(() => input.current?.focus(), 0); return; }
    onPx(Number(v));
  };
  const onType = (text: string) => {
    setRaw(text);
    const n = Math.round(Number(text.replace(",", ".")));
    if (text.trim() !== "" && Number.isFinite(n) && n >= 0 && n <= 256) onPx(n);
  };
  const words = levelWords(px);

  const rows = sizes ? losses(sizes, px, imgsz) : [];
  const hit = rows.filter((r) => r.lost > 0);
  const total = rows.reduce((a, r) => a + r.n, 0);
  const lost = rows.reduce((a, r) => a + r.lost, 0);
  const worst = hit[0];
  const heavy = Boolean(sizes && worst && worst.share >= HEAVY);
  const up = heavy ? betterImgsz(sizes!, px, imgsz) : null;
  const down = heavy ? lowerLevel(sizes!, px, imgsz) : null;

  return (
    <div className="mo">
      <div className="mo-pick">
        <Field label="Оставлять объекты от уровня">
          {(id) => <Select id={id} full value={px === 0 ? "0" : exact ? String(px) : "own"} onChange={onSelect} options={options} />}
        </Field>
        <Field label="Или свой размер — меньшая сторона">
          {(id) => (
            <span className="mo-px">
              <Input ref={input} id={id} type="number" min={0} max={256} step={1} value={raw} inputMode="numeric"
                onChange={(e) => onType(e.target.value)} onBlur={() => setRaw(String(px))} />
              <span>px</span>
            </span>
          )}
        </Field>
      </div>
      <p className="mo-words">
        <LevelTag px={px} />
        <span>{words.text}{px > 0 && <> Остаются объекты от <b>{px} px</b>.</>}</span>
      </p>

      <LevelScale px={px} onPick={onPx} />

      {sizes && px > 0 && sizes.frames.length > 0 && (
        <div className="mo-frames">
          <span className="t-xs t-muted">На кадрах набора при входе {imgsz} px это</span>
          <ul>
            {sizes.frames.slice(0, 3).map((f) => {
              const [w, h] = scaled(imgsz, f);
              return (
                <li key={`${f.w}x${f.h}`}>
                  <span className="ui-mono">{f.w}×{f.h}</span>
                  <span className="t-faint">→ {w}×{h}</span>
                  <b className="ui-mono">от {sourcePx(px, imgsz, f)} px</b>
                  <span className="t-faint">{ru(f.frames)} образцов</span>
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {px > 0 && (
        <div className="mo-act">
          <span className="t-sm mo-q">Что сделать с объектом меньше порога</span>
          <div className="mo-modes" role="radiogroup" aria-label="Что сделать с мелким объектом">
            <Radio name="min-mode" checked={mode === "paint"} onChange={() => onMode("paint")}
              title={<>Закрасить серым <span className="key-rec">советую</span></>}
              hint="Пиксели объекта заливаются серым, как поля кадра. Модель не учит его ни объектом, ни фоном." />
            <Radio name="min-mode" checked={mode === "drop"} onChange={() => onMode("drop")}
              title="Только убрать разметку"
              hint="Пиксели остаются. Модель учит такой объект как фон и потом реже находит похожие." />
          </div>
          <Check checked={val} onChange={onVal}>
            Тот же порог в val <span className="t-faint">— метрики по тем же правилам; без него мелкие объекты в val считаются пропусками</span>
          </Check>
        </div>
      )}

      <div className="mo-loss">
        <div className="mo-loss-h">
          <b>Что уйдёт при входе {imgsz} px</b>
          {sizes && px > 0 && total > 0 && <span className="ui-mono t-sm">{ru(lost)} из {ru(total)} объектов · {pct(lost / total)}</span>}
        </div>
        {sizesError ? (
          <p className="t-sm t-muted">Размеры объектов не посчитались: {sizesError} Порог при этом работает.</p>
        ) : !sizes ? (
          <p className="mo-wait"><span className="mo-spin" aria-hidden="true" />Считаю размеры объектов набора…</p>
        ) : total === 0 ? (
          <p className="t-sm t-muted">В наборе нет размеченных объектов — считать нечего.</p>
        ) : px === 0 ? (
          <p className="t-sm t-muted">Порог выключен — учатся все {ru(total)} объектов, даже те, что модель не в силах найти.</p>
        ) : hit.length === 0 ? (
          <p className="t-sm t-muted">Ни один объект набора не меньше {px} px — порог ничего не уберёт.</p>
        ) : (
          <>
            <table className="mo-loss-t">
              <tbody>
                {hit.slice(0, 6).map((r) => (
                  <tr key={r.name} className={cx(r.share >= HEAVY && "heavy")}>
                    <td><span className="mo-sw" style={{ background: r.color }} />{r.name}</td>
                    <td className="r ui-mono">{ru(r.lost)} <span className="t-faint">из {ru(r.n)}</span></td>
                    <td className="mo-loss-bar"><i style={{ width: `${Math.max(2, r.share * 100)}%` }} /></td>
                    <td className="r ui-mono">{pct(r.share)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="t-xs t-faint">
              {hit.length > 6 ? `Ещё ${count(hit.length - 6, "класс теряет", "класса теряют", "классов теряют")} меньше. ` : ""}
              {rows.length - hit.length > 0 ? `${count(rows.length - hit.length, "класс", "класса", "классов")} — без потерь.` : ""}
            </p>
          </>
        )}
        {heavy && (up || down) && (
          <Notice tone="warn">
            «{worst!.name}» теряет {pct(worst!.share)} объектов — такой класс модель почти не выучит.
            <span className="mo-fixes">
              {up && <Button size="sm" icon="zin" onClick={() => onImgsz(up.imgsz)}>Учить на {up.imgsz} px — уйдёт {pct(up.share)}</Button>}
              {down && <Button size="sm" variant="ghost" icon="minus" onClick={() => onPx(down.px)}>Порог {down.px} px — уйдёт {pct(down.share)}</Button>}
            </span>
          </Notice>
        )}
      </div>
      <p className="t-xs t-faint mo-how"><Icon name="info" size={12} />Меряется меньшая сторона рамки, у контура — его охвата, после приведения кадра к {imgsz} px по длинной стороне. Ячейка P3 — шаг самой мелкой головы YOLO, 8 px.</p>
    </div>
  );
}
