// Окно запуска обучения. Ключевые решения — сверху крупно: название, набор и модель, размер входа,
// мелкие объекты, аугментации на лету. Числа и ручки — ниже и свёрнуты. Итог запуска справа повторяет
// главное, щелчок по строке ведёт к полю (макет .most/previews/train-forms, принят 29.11.2026).
// Умолчания и пределы — с сервера, своих чисел нет.

import { useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import * as augApi from "../../../api/aug";
import type { GraphSummary } from "../../../api/aug";
import * as runsApi from "../../../api/runs";
import type { ModelRow, ParamSpec, ParamValue, Run } from "../../../api/runs";
import * as setsApi from "../../../api/trainsets";
import type { SetSizes, TrainSet } from "../../../api/trainsets";
import { Badge, Button, Check, Dialog, Field, Icon, Input, LinkButton, Notice, Radio, Seg, Select, StackBar, cx } from "../../../ui";
import type { IconName } from "../../../ui";
import CpuConfirm, { refusalOf, type CardRefusal } from "../../hardware/CpuConfirm";
import { count, ru } from "../../ru";
import Sep, { withSep } from "../../Sep";
import { gb, useGpuState } from "../../shell/useGpuState";
import MinObject from "./MinObject";
import type { MinMode } from "./MinObject";
import { HEAVY, losses, pct, scaled } from "./minObjectMath";
import { AUG_KEYS, augModeOf, onlineReady, type AugMode } from "./runs";

const TASK_OF: Record<string, "detect" | "segment"> = { bbox: "detect", polygon: "segment" };

const LABEL: Record<string, string> = {
  epochs: "Эпох", imgsz: "Размер входа", batch: "Батч на карту", patience: "Стоп без улучшения, эпох",
  optimizer: "Оптимизатор", lr0: "Скорость обучения (lr0)", lrf: "Конечная доля скорости (lrf)",
  momentum: "Момент", weight_decay: "Затухание весов", warmup_epochs: "Разогрев, эпох",
  cos_lr: "Косинусный график скорости", freeze: "Заморозить первых слоёв", dropout: "Dropout",
  label_smoothing: "Сглаживание меток", seed: "Зерно", workers: "Загрузчиков данных",
  hsv_h: "Тон (hsv_h)", hsv_s: "Насыщенность (hsv_s)", hsv_v: "Яркость (hsv_v)", degrees: "Поворот, °",
  translate: "Сдвиг, доля", scale: "Масштаб, ±доля", shear: "Скос, °", perspective: "Перспектива",
  flipud: "Отражение ↕, p", fliplr: "Отражение ↔, p", bgr: "Перестановка каналов, p", mosaic: "Мозаика, p",
  mixup: "Mixup, p", copy_paste: "Copy-paste, p", close_mosaic: "Без мозаики последние N эпох",
  graph_close_mosaic: "Без мозаики в конце, эпох",
};
const LENGTH = ["epochs", "batch", "patience"];
const FINE = ["optimizer", "lr0", "lrf", "momentum", "weight_decay", "warmup_epochs", "freeze", "dropout",
  "label_smoothing", "seed", "workers", "cos_lr"];
const SIZES = [
  { v: 640, t: "быстро", d: "мелкие объекты теряются" },
  { v: 960, t: "для мелких", d: "≈ 2,3× памяти и времени" },
  { v: 1280, t: "очень мелкие", d: "≈ 4× памяти и времени" },
];
const AUG_CARDS: { value: AugMode; title: string; hint: string }[] = [
  { value: "yolo", title: "Встроенные YOLO", hint: "Мозаика, масштаб, отражение, цвет — на каждой эпохе свои. Подходит почти всегда." },
  { value: "online", title: "Онлайн-граф", hint: "Свой граф аугментаций с одним «Источником» на каждом кадре каждой эпохи." },
  { value: "off", title: "Без аугментаций", hint: "Модель видит одни и те же кадры и к десятой эпохе запоминает их." },
];

/** Что повторить: набор, модель и параметры прогона. */
export interface RunSeed { setId?: string; model?: string; params?: Record<string, unknown>; name?: string }

export function seedOf(run: Run): RunSeed {
  return { setId: run.set?.id, model: run.base_model, params: run.params, name: `${run.name} (повтор)` };
}

export default function RunDialog({ code, seed, onClose, onStarted }: {
  code: string;
  seed: RunSeed;
  onClose: () => void;
  onStarted: (run: Run) => void;
}) {
  const [sets, setSets] = useState<TrainSet[] | null>(null);
  const [setId, setSetId] = useState(seed.setId ?? "");
  const [models, setModels] = useState<ModelRow[]>([]);
  const [spec, setSpec] = useState<Record<string, ParamSpec>>({});
  const [augDefaults, setAugDefaults] = useState<Record<string, number>>({});
  const [model, setModel] = useState("");
  const [values, setValues] = useState<Record<string, ParamValue>>({});
  const [name, setName] = useState("");
  const [named, setNamed] = useState(Boolean(seed.name));
  const [fine, setFine] = useState(false);
  const [knobs, setKnobs] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // Карта не вмещает обучение или выключена — окно «на процессоре или отменить».
  const [refusal, setRefusal] = useState<CardRefusal | null>(null);
  // Графы для онлайн-режима: подключённые к проекту и свои.
  const [graphs, setGraphs] = useState<GraphSummary[] | null>(null);
  // Размеры объектов набора — один раз на набор; на вход и порог окно пересчитывает само.
  const [sizes, setSizes] = useState<SetSizes | null>(null);
  const [sizesError, setSizesError] = useState<string | null>(null);
  const [flash, setFlash] = useState<string | null>(null);
  const main = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setsApi.listSets(code).then((got) => {
      const ready = got.sets.filter((s) => s.status === "ready");
      setSets(ready);
      setSetId((cur) => (ready.some((s) => s.id === cur) ? cur : ready[0]?.id ?? ""));
    }).catch((e) => setError((e as Error).message));
    augApi.projectGraphs(code).then((got) => setGraphs([...got.graphs, ...got.mine]))
      .catch(() => setGraphs([]));
  }, [code]);

  useEffect(() => {
    if (!setId) return;
    let alive = true;
    setSizes(null);
    setSizesError(null);
    setsApi.setSizes(code, setId)
      .then((got) => { if (alive) setSizes(got); })
      .catch((e) => { if (alive) setSizesError((e as Error).message); });
    return () => { alive = false; };
  }, [code, setId]);

  const set = sets?.find((s) => s.id === setId) ?? null;
  const task = set ? TASK_OF[set.kind] ?? "detect" : null;
  const hasGraph = Boolean(set?.graph);

  // Модели и схема — под задачу набора; значения повтора поверх умолчаний
  useEffect(() => {
    if (!task) return;
    runsApi.listModels(task).then((got) => {
      setModels(got.models);
      setSpec(got.params);
      setAugDefaults(got.aug_defaults);
      setModel((cur) => [cur, seed.model].find((m) => m && got.models.some((x) => x.id === m)) ?? got.models[0]?.id ?? "");
      const init: Record<string, ParamValue> = {};
      for (const [key, s] of Object.entries(got.params)) {
        const given = seed.params?.[key];
        if (["number", "string", "boolean"].includes(typeof given)) init[key] = given as ParamValue;
        else if (s.default !== null && s.default !== undefined) init[key] = s.default;
      }
      setValues(init);
    }).catch((e) => setError((e as Error).message));
  }, [task, seed]);

  useEffect(() => {
    if (named) return;
    if (set && model) setName(`${set.name} — ${model}`);
  }, [set, model, named]);
  useEffect(() => { if (seed.name) setName(seed.name); }, [seed.name]);

  const chosen = useMemo(() => models.find((m) => m.id === model), [models, model]);
  const mode = augModeOf(values.augment_mode);
  const usable = useMemo(() => (graphs ?? []).filter(onlineReady), [graphs]);
  // Выбранный граф — его версия; повтор обучения приносит её же, даже если граф сменил голову.
  const graphVersion = typeof values.aug_graph === "string" ? values.aug_graph : "";
  const pickable = usable.some((g) => g.version_id === graphVersion) || !graphVersion ? usable
    : [...usable, { id: graphVersion, name: "версия из повтора", version: 0, version_id: graphVersion } as GraphSummary];
  const setValue = (key: string, value: ParamValue) => setValues((v) => ({ ...v, [key]: value }));
  const changed = AUG_KEYS.filter((k) => values[k] !== undefined && augDefaults[k] !== undefined && values[k] !== augDefaults[k]);

  // Несколько карт на одно обучение: по выбору, по умолчанию одна, ждёт все карты сразу; батч — на каждую
  // карту (решение 11.10.2026). Выше общего 64 ultralytics перестаёт копить шаги — учится иначе, чем на одной.
  const live = useGpuState()?.cards.length ?? 0;
  const gpus = Math.min(Math.max(1, Number(values.gpus ?? 1)), Math.max(1, live));
  const batch = Number(values.batch ?? 16);
  const imgsz = Number(values.imgsz ?? 640);
  const total = batch * gpus;
  const hasMin = Boolean(spec.min_object);
  const px = Number(values.min_object ?? 0);
  const minMode: MinMode = values.min_object_mode === "drop" ? "drop" : "paint";
  const minVal = values.min_object_val !== false;
  const [vram, setVram] = useState<{ want_mb: number; source: string } | null>(null);
  const seq = useRef(0);
  useEffect(() => {
    if (!model || !task) return;
    const n = ++seq.current;
    const t = window.setTimeout(() => {
      runsApi.modelVram({ model, task, imgsz, batch, gpus })
        .then((got) => { if (n === seq.current) setVram(got); })
        .catch(() => { if (n === seq.current) setVram(null); });
    }, 250);
    return () => window.clearTimeout(t);
  }, [model, task, imgsz, batch, gpus]);

  const start = async (device?: "cpu") => {
    if (!set) return;
    setBusy(true);
    setError(null);
    try {
      const params: Record<string, ParamValue> = {};
      for (const [key, value] of Object.entries(values)) {
        // Ручки YOLO — только в режиме YOLO, граф — только онлайн: сервер всё равно
        // отбросит лишнее, но и страница обучения не должна показывать того, чего не было.
        if (mode !== "yolo" && AUG_KEYS.includes(key)) continue;
        if (mode !== "online" && (key === "aug_graph" || key === "graph_close_mosaic")) continue;
        if (px === 0 && (key === "min_object_mode" || key === "min_object_val")) continue;
        if (value === "" || value === null || value === undefined) continue;
        params[key] = value;
      }
      params.augment_mode = mode;
      if ("gpus" in params) params.gpus = gpus;
      const run = await runsApi.startRun(code, { set_id: set.id, model, name: name.trim(), params, ...(device ? { device } : {}) });
      setRefusal(null);
      onStarted(run);
    } catch (e) {
      const why = refusalOf(e);
      if (why) setRefusal(why);
      else setError((e as Error).message);
      setBusy(false);
    }
  };

  const field = (key: string) => {
    const s = spec[key];
    if (!s) return null;
    const label = LABEL[key] ?? key;
    if (s.type === "bool") {
      return <Check key={key} checked={Boolean(values[key])} onChange={(v) => setValue(key, v)}>{label}</Check>;
    }
    if (s.type === "str" && s.choices) {
      return (
        <Field key={key} label={label}>
          {(id) => <Select id={id} full value={String(values[key] ?? s.default ?? "")} onChange={(v) => setValue(key, v)}
            options={s.choices!.map((c) => ({ value: c, label: c }))} />}
        </Field>
      );
    }
    const cur = values[key];
    const off = s.default !== undefined && s.default !== null && cur !== undefined && cur !== s.default;
    return (
      <Field key={key} label={<span title={key} className={cx(off && "rn-changed")}>{label}</span>}>
        {(id) => (
          <Input id={id} type="number" min={s.min} max={s.max} step={s.step ?? (s.type === "int" ? 1 : "any")}
            value={cur === undefined || cur === null ? "" : String(cur)}
            placeholder={s.default === null || s.default === undefined ? "авто" : undefined}
            onChange={(e) => {
              const raw = e.target.value;
              if (raw === "") setValues((v) => { const next = { ...v }; delete next[key]; return next; });
              else setValue(key, Number(raw));
            }} />
        )}
      </Field>
    );
  };

  // Итог: щелчок по строке — к разделу, раздел ненадолго подсвечивается
  const go = (id: string) => {
    main.current?.querySelector<HTMLElement>(`[data-sec="${id}"]`)?.scrollIntoView({ behavior: "smooth", block: "start" });
    setFlash(id);
    window.setTimeout(() => setFlash((f) => (f === id ? null : f)), 1200);
  };

  const frame = sizes?.frames[0];
  const loss = sizes ? losses(sizes, px, imgsz) : [];
  const lostAll = loss.reduce((a, r) => a + r.lost, 0);
  const objects = loss.reduce((a, r) => a + r.n, 0);
  const heavy = loss.filter((r) => r.share >= HEAVY);
  const knobLine = withSep([
    `мозаика ${values.mosaic ?? "—"}`, `масштаб ±${values.scale ?? "—"}`, `отражение ↔ ${values.fliplr ?? "—"}`,
    `HSV ${values.hsv_h ?? "—"} / ${values.hsv_s ?? "—"} / ${values.hsv_v ?? "—"}`, `без мозаики последние ${values.close_mosaic ?? "—"} эпох`,
  ].map(String));

  const recap: { id: string; icon: IconName; label: string; value: ReactNode; sub?: ReactNode; warn?: boolean }[] = [
    { id: "set", icon: "layers", label: "Набор", value: set?.name ?? "—",
      sub: set?.counts ? withSep([`${ru(set.counts.samples)} образцов`, `val ${ru(set.counts.val)}`]) : undefined },
    { id: "set", icon: "cpu", label: "Модель", value: chosen?.name ?? "—",
      sub: withSep([task === "segment" ? "сегментация" : "детекция", values.pretrained === false ? "с нуля" : "предобучена"]),
      warn: values.pretrained === false },
    { id: "imgsz", icon: "scan", label: "Размер входа", value: `${imgsz} px`,
      sub: frame ? `${frame.w}×${frame.h} → ${scaled(imgsz, frame).join("×")}` : undefined },
    ...(hasMin ? [{ id: "small", icon: "target" as IconName, label: "Мелкие объекты",
      value: px ? <>от {px} px<Sep />{minMode === "paint" ? "закрасить" : "убрать разметку"}</> : "не отбрасывать",
      sub: px && sizes && objects ? <>уйдёт {ru(lostAll)} из {ru(objects)}{heavy.length ? <><Sep />«{heavy[0].name}» −{pct(heavy[0].share)}</> : null}</> : undefined,
      warn: heavy.length > 0 }] : []),
    { id: "aug", icon: "sparkle", label: "Аугментации на лету",
      value: mode === "yolo" ? "Встроенные YOLO" : mode === "online" ? "Онлайн-граф" : "Без аугментаций",
      sub: mode === "yolo" ? (changed.length ? `изменено ручек: ${changed.length}` : "рекомендуемые значения")
        : mode === "online" ? (pickable.find((g) => (g.version_id ?? g.id) === graphVersion)?.name ?? "граф не выбран") : "запомнит кадры к 10-й эпохе",
      warn: mode === "off" || (mode === "online" && !graphVersion) },
    { id: "len", icon: "clock", label: "Сколько учить", value: `${values.epochs ?? "—"} эпох · батч ${batch}${gpus > 1 ? ` × ${gpus} карты` : ""}`,
      sub: values.patience === 0 ? "без ранней остановки" : `стоп после ${values.patience ?? "—"} эпох без улучшения` },
  ];

  const sec = (id: string, key: boolean, title: string, why: ReactNode, body: ReactNode, aside?: ReactNode) => (
    <section data-sec={id} className={cx(key ? "key-sec" : "key-plain", flash === id && "key-flash")}>
      <header>
        <div><h4>{title}</h4>{why && <p>{why}</p>}</div>
        {aside}
      </header>
      {body}
    </section>
  );

  const empty = sets !== null && sets.length === 0;
  return (
    <Dialog open onOpenChange={(v) => { if (!v) onClose(); }} width={1060} height={860} modalLock bare className="rn-dlg"
      title={seed.params ? "Повторить обучение" : "Новое обучение"}
      footer={<>
        <Button variant="ghost" onClick={onClose}>Отмена</Button>
        <Button variant="primary" icon="play" disabled={busy || !model || !set || (mode === "online" && !graphVersion)}
          onClick={() => void start()}>
          {busy ? "Ставлю в очередь…" : "Запустить"}
        </Button>
      </>}>
      {empty ? (
        <div className="rn-empty">
          <Notice tone="warn">Готовых наборов нет — учиться не на чем. Соберите набор в разделе «Наборы».</Notice>
          <LinkButton icon="plus" to={`/projects/${code}/training/new`}>Собрать набор</LinkButton>
        </div>
      ) : (
        <div className="rn-run">
          <div className="rn-main" ref={main}>
            {error && <Notice tone="error" onClose={() => setError(null)}>{error}</Notice>}
            {refusal && (
              <CpuConfirm refusal={refusal} busy={busy} onCancel={() => setRefusal(null)} onCpu={() => void start("cpu")}
                onFit={(fit) => {
                  setValues((v) => ({ ...v, ...(fit.imgsz ? { imgsz: fit.imgsz, batch: 1 } : { batch: fit.batch ?? 1 }) }));
                  setRefusal(null);
                }} />
            )}

            {sec("set", true, "Набор и модель", "Вид разметки набора решает задачу: контуры — сегментация, рамки — детекция.", <>
              <Field label="Название обучения" hint={named ? undefined : "Собирается из набора и модели, пока вы его не измените."}>
                {(id) => <Input id={id} value={name} onChange={(e) => { setName(e.target.value); setNamed(true); }} />}
              </Field>
              <div className="rn-form-2">
                <Field label="Набор" hint={set?.counts ? withSep([`${ru(set.counts.samples)} образцов`, `train ${ru(set.counts.train)}`, `val ${ru(set.counts.val)}`, set.kind === "polygon" ? "контуры" : "рамки"]) : undefined}>
                  {(id) => <Select id={id} full value={setId || undefined} onChange={setSetId} placeholder="Загружаю…"
                    options={(sets ?? []).map((s) => ({ value: s.id, label: s.name, hint: s.kind === "polygon" ? "контуры" : "рамки" }))} />}
                </Field>
                <Field label={<>Модель<Sep />{task === "segment" ? "сегментация" : "детекция"}</>}
                  hint={chosen ? (chosen.builtin ? (chosen.cached ? "Предобучена на COCO, веса уже на томе"
                    : "Весов на томе нет — первый запуск начнёт со скачивания") : "Своя модель, учится от принесённых весов") : undefined}>
                  {(id) => <Select id={id} full value={model || undefined} onChange={setModel} placeholder="Загружаю…"
                    options={models.map((m) => ({ value: m.id, label: m.name, hint: withSep([m.size, m.note, m.builtin ? "" : "своя"]) }))} />}
                </Field>
              </div>
              {chosen?.builtin && chosen.scratch && (
                <Check checked={values.pretrained === false} onChange={(v) => setValue("pretrained", !v)}>
                  Учить с нуля, без предобученных весов <span className="t-faint">— нужно в десятки раз больше кадров</span>
                </Check>
              )}
            </>)}

            {sec("imgsz", true, "Размер входа", "Кадр уменьшается до этого размера по длинной стороне. Больше вход — крупнее мелкие объекты, но дольше эпоха.", (
              <div className="rn-sizes" role="group" aria-label="Размер входа">
                {SIZES.map((s) => (
                  <button key={s.v} type="button" aria-pressed={imgsz === s.v} onClick={() => setValue("imgsz", s.v)}>
                    <b className="ui-mono">{s.v}</b><span>{s.t}</span><small>{s.d}</small>
                  </button>
                ))}
                <label className={cx("rn-sizes-own", !SIZES.some((s) => s.v === imgsz) && "on")}>
                  <span>свой, кратный 32</span>
                  <Input type="number" min={spec.imgsz?.min ?? 64} max={spec.imgsz?.max ?? 2048} step={32} value={String(imgsz)}
                    aria-label="Свой размер входа" onChange={(e) => e.target.value && setValue("imgsz", Number(e.target.value))} />
                </label>
              </div>
            ), (
              <span className="key-note">
                {frame && <>{frame.w}×{frame.h} → <b>{scaled(imgsz, frame).join("×")}</b></>}
                {vram && <><Sep />≈ {gb(vram.want_mb)} ГБ на карту</>}
              </span>
            ))}

            {(hasMin || !models.length) && sec("small", true, "Мелкие объекты",
              "Объект меньше порога модель не находит — он только сбивает обучение. Такие объекты убираются из разметки.", (
                hasMin ? (
                  <MinObject px={px} onPx={(v) => setValue("min_object", v)} mode={minMode} onMode={(m) => setValue("min_object_mode", m)}
                    val={minVal} onVal={(v) => setValue("min_object_val", v)} imgsz={imgsz}
                    onImgsz={(v) => { setValue("imgsz", v); go("imgsz"); }} sizes={sizes} sizesError={sizesError} />
                ) : error ? (
                  <p className="t-sm t-muted">Порог появится, когда загрузятся параметры обучения.</p>
                ) : (
                  <p className="mo-wait"><span className="mo-spin" aria-hidden="true" />Загружаю параметры обучения…</p>
                )
              ))}

            {sec("aug", true, "Аугментации на лету", hasGraph
              ? <>В наборе уже лежат копии из графа «{set?.graph?.name}» v{set?.graph?.version} — они одни и те же на всех эпохах. Поверх них выберите, чем искажать кадры на лету.</>
              : "Чем искажать кадры на каждой эпохе. Без этого модель запоминает обучающие кадры.", <>
                <div className="key-cards" role="radiogroup" aria-label="Аугментации на лету">
                  {AUG_CARDS.map((c) => (
                    <Radio key={c.value} name="aug-mode" checked={mode === c.value} onChange={() => setValue("augment_mode", c.value)}
                      title={<>{c.title}{c.value === "yolo" && <span className="key-rec">советую</span>}</>} hint={c.hint} />
                  ))}
                </div>
                {mode === "yolo" && (
                  <div className="rn-knobs">
                    <button type="button" className="rn-knob-fold" aria-expanded={knobs} onClick={() => setKnobs((v) => !v)}>
                      <Icon name="chevD" size={14} />
                      <span><b>Ручки YOLO</b>{changed.length ? <Badge tone="var(--st-skip)">изменено: {changed.length}</Badge>
                        : <span className="t-faint"> · рекомендуемые ultralytics</span>}</span>
                      {!knobs && <small className="t-ell">{knobLine}</small>}
                    </button>
                    {changed.length > 0 && (
                      <Button size="sm" variant="ghost" icon="undo" className="rn-reset"
                        onClick={() => setValues((v) => ({ ...v, ...augDefaults, augment_mode: "yolo" }))}>Вернуть рекомендуемые</Button>
                    )}
                    {knobs && <div className="rn-form-4">{AUG_KEYS.map(field)}</div>}
                  </div>
                )}
                {mode === "online" && (
                  <>
                    <div className="rn-form-2">
                      <Field label="Граф" hint="Встроенные YOLO при этом выключены; в последние эпохи мозаика, mixup и copy-paste графа пропускают кадр.">
                        {(id) => <Select id={id} full value={graphVersion || undefined}
                          placeholder={graphs === null ? "Загружаю…" : pickable.length ? "Выберите граф" : "Подходящих графов нет"}
                          onChange={(v) => setValue("aug_graph", v)}
                          options={pickable.map((g) => ({ value: g.version_id ?? g.id, label: g.name, hint: g.version ? `v${g.version}` : undefined }))} />}
                      </Field>
                      {field("graph_close_mosaic")}
                    </div>
                    {graphs !== null && !usable.length && (
                      <Notice tone="warn">Онлайн подходит только граф с одним «Источником». Соберите такой
                        в <Link to="/augment">графах аугментаций</Link> — мозаика, аффинное и HSV «как у YOLO» там в группе «В стиле YOLO».</Notice>
                    )}
                  </>
                )}
                {mode === "off" && <Notice tone="warn">Без аугментаций сто эпох на одних и тех же кадрах — это запоминание: потери обучения падают, а на проверке растут.</Notice>}
              </>)}

            {sec("len", false, "Сколько учить", null, <>
              <div className="rn-len">{LENGTH.map(field)}</div>
              {live > 1 && (
                <>
                  <div className="rn-gpu">
                    <Seg size="sm" label="Карт на обучение" value={String(gpus)} onChange={(v) => setValue("gpus", Number(v))}
                      options={Array.from({ length: live }, (_, i) => ({ value: String(i + 1), label: count(i + 1, "карта", "карты", "карт") }))} />
                    <span className="rn-gpu-l">
                      {gpus === 1 ? "ждёт одну свободную карту" : <><b>по {batch} на карту</b><Sep />общий батч {total}<Sep />ждёт <b>{count(gpus, "карту", "карты", "карт")} сразу</b></>}
                    </span>
                  </div>
                  {total > 64 && (
                    <Notice tone="warn">Общий батч {total} больше 64 — обучение пойдёт иначе, чем на одной карте.
                      Как на одной — батч до {Math.max(1, Math.floor(64 / gpus))} на карту.</Notice>
                  )}
                </>
              )}
            </>)}

            <section className="key-plain">
              <button type="button" className="rn-fold" aria-expanded={fine} onClick={() => setFine((v) => !v)}>
                <Icon name="chevD" size={14} />Тонкая настройка: оптимизатор, регуляризация, зерно
              </button>
              {fine && <div className="rn-form-4">{FINE.map(field)}</div>}
            </section>
          </div>

          <aside className="rn-side" aria-label="Итог запуска">
            <h5>Итог запуска</h5>
            <ul className="recap">
              {recap.map((r, i) => (
                <li key={i}>
                  <button type="button" className={cx(r.warn && "warn")} onClick={() => go(r.id)}>
                    <Icon name={r.warn ? "alert" : r.icon} size={14} />
                    <span className="recap-l">{r.label}</span>
                    <span className="recap-v">{r.value}</span>
                    {r.sub && <span className="recap-s">{r.sub}</span>}
                  </button>
                </li>
              ))}
            </ul>
            {hasMin && px > 0 && sizes && objects > 0 && (
              <div className="rn-side-bar">
                <StackBar height={8} parts={[{ value: objects - lostAll, color: "var(--st-done)", label: "останутся" },
                  { value: lostAll, color: "var(--faint)", label: "уйдут" }]} />
                <span className="t-xs t-muted">останутся {ru(objects - lostAll)} объектов из {ru(objects)}</span>
              </div>
            )}
            <p className="t-xs t-faint">Обучение встанет в очередь и начнётся, когда освободится карта.</p>
          </aside>
        </div>
      )}
    </Dialog>
  );
}
