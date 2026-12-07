// «Слить таски» (решение 07.12.2026): выбранные таски становятся одной — одной из них или новой.
// Окно общее у доски (выбор карточек) и страницы таски (она остаётся). Сливает админ проекта.

import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { getProject, listTasks, mergeTasks, previewTaskMerge } from "../../../auth/api";
import type { MergePreview, ProjectDetail, TaskLight, TaskStatus } from "../../../auth/api";
import { Badge, Button, Check, Dialog, Field, Icon, Input, Notice, Radio, Select } from "../../../ui";
import { withSep } from "../../Sep";
import { count, ru } from "../../ru";
import { STATUS } from "./tasks";

// Как на сервере: новая таска встаёт в самое рабочее из состояний слитых
const STATUS_ORDER: TaskStatus[] = ["in_progress", "updating", "queued", "done"];
const frameWord = (n: number) => count(n, "кадр", "кадра", "кадров");
const videoWord = (n: number) => count(n, "ролик", "ролика", "роликов");

export function TaskMerge({ code, tasks, initial, into, onClose, onMerged }: {
  code: string;
  /** Таски проекта; нет — окно спросит их само. */
  tasks?: TaskLight[];
  /** Отмеченные сразу. */
  initial: string[];
  /** Какая останется сначала; null — новая. */
  into: string | null;
  onClose: () => void;
  /** Слито: id оставшейся и строка итога. */
  onMerged: (taskId: string, text: string) => void;
}) {
  // Страница таски живёт вне оболочки проекта — датасеты окно спрашивает само
  const [projectDatasets, setProjectDatasets] = useState<ProjectDetail["datasets"]>([]);
  const [loaded, setLoaded] = useState<TaskLight[] | null>(tasks ?? null);
  const [picked, setPicked] = useState(() => new Set(initial));
  const [keep, setKeep] = useState(into ?? "new");
  const [name, setName] = useState("");
  // null — датасет оставшейся таски, пока не выбрали другой
  const [dataset, setDataset] = useState<string | null>(null);
  const [datasetName, setDatasetName] = useState("");
  const [moveAccepted, setMoveAccepted] = useState(true);
  const [query, setQuery] = useState("");
  const [preview, setPreview] = useState<MergePreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let alive = true;
    getProject(code).then((d) => alive && setProjectDatasets(d.datasets), (e) => alive && setError((e as Error).message));
    if (!tasks) listTasks(code).then((r) => alive && setLoaded(r.tasks), (e) => alive && setError((e as Error).message));
    return () => { alive = false; };
  }, [code, tasks]);

  // Числа и запреты (агент, сдача, нарезка) — с сервера, на каждый новый состав
  const key = [...picked].sort().join(",");
  useEffect(() => {
    setPreview(null);
    setError(null);
    if (!key.includes(",")) return;
    let alive = true;
    previewTaskMerge(code, key.split(","))
      .then((p) => alive && setPreview(p), (e) => alive && setError((e as Error).message));
    return () => { alive = false; };
  }, [code, key]);

  const open = (loaded ?? []).filter((t) => t.status !== "closed");
  const chosen = open.filter((t) => picked.has(t.id));
  const q = query.trim().toLowerCase();
  const shown = q ? open.filter((t) => picked.has(t.id) || t.name.toLowerCase().includes(q)) : open;
  // Снятая с отметки оставшаяся уступает место первой отмеченной
  const kept = keep === "new" ? null : chosen.find((t) => t.id === keep) ?? chosen[0] ?? null;
  const gone = chosen.filter((t) => t !== kept);
  const stats = (id: string) => preview?.tasks.find((p) => p.id === id);
  const frames = gone.reduce((s, t) => s + (stats(t.id)?.frames ?? 0), 0);
  const videos = gone.reduce((s, t) => s + (stats(t.id)?.videos ?? 0), 0);
  const status = STATUS_ORDER.find((s) => chosen.some((t) => t.status === s)) ?? "queued";

  // Датасет по умолчанию — оставшейся; у новой — первый, куда кто-то из слитых уже сдаёт
  const base = (kept ?? chosen.find((t) => t.target_dataset?.id) ?? chosen[0])?.target_dataset ?? null;
  const ds = dataset ?? base?.id ?? "new";
  const newName = datasetName.trim() || (base && !base.id ? base.name : kept?.name ?? name.trim());
  const target = ds === "new" ? newName : projectDatasets.find((d) => d.id === ds)?.name ?? "";
  const usedBy = (id: string) => chosen.filter((t) => t.target_dataset?.id === id).map((t) => `«${t.name}»`);
  const datasets = [...projectDatasets].sort((a, b) => Number(usedBy(b.id).length > 0) - Number(usedBy(a.id).length > 0));
  // Принятые не в выбранном датасете — им и нужен выбор
  const away = (preview?.accepted ?? []).filter((a) => a.id !== ds);
  const awayCount = away.reduce((s, a) => s + a.n, 0);
  const ready = !busy && chosen.length >= 2 && !!preview && (!!kept || !!name.trim()) && !!target;

  function toggle(id: string, on: boolean) {
    const next = new Set(picked);
    if (on) next.add(id);
    else next.delete(id);
    setPicked(next);
  }

  async function submit(e?: FormEvent) {
    e?.preventDefault();
    if (!ready) return;
    setBusy(true);
    setError(null);
    try {
      const res = await mergeTasks(code, {
        task_ids: chosen.map((t) => t.id),
        into: kept?.id ?? null,
        ...(kept ? {} : { name: name.trim() }),
        target_dataset_id: ds === "new" ? null : ds,
        target_dataset_name: ds === "new" ? newName : null,
        move_accepted: moveAccepted,
      });
      onMerged(res.task_id, [
        `Таски слиты: перешло ${frameWord(res.frames)}, ${videoWord(res.videos)}`,
        res.moved ? `, принятых перенесено в «${target}» — ${ru(res.moved)}` : "",
        res.missing ? `. У ${frameWord(res.missing)} нет файла на томе — перенесены только записью` : "",
        ".",
      ].join(""));
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={(v) => { if (!v) onClose(); }} width={620} modalLock closable={!busy}
      title="Слить таски" desc="Выбранные таски станут одной: кадры, ролики, вопросы и история перейдут в оставшуюся."
      footer={<>
        <Button variant="ghost" disabled={busy} onClick={onClose}>Отмена</Button>
        <Button variant="primary" icon="merge" disabled={!ready} type="submit" form="task-merge-form">
          {busy ? "Сливаю…" : `Слить ${count(chosen.length, "таску", "таски", "тасок")}`}
        </Button>
      </>}>
      <form className="transfer-form" id="task-merge-form" onSubmit={submit}>
        {error && <Notice tone="error">{error}</Notice>}
        <section className="transfer-videos" aria-label="Таски для слияния">
          <div className="transfer-videos-head">
            <b className="t-sm">Таски</b>
            <span className="t-xs t-muted">{chosen.length} из {open.length}{chosen.length < 2 && " · отметьте хотя бы две"}</span>
          </div>
          {open.length > 8 && <div className="tm-search">
            <Input icon="search" type="search" placeholder="Найти таску" aria-label="Найти таску" value={query}
              onChange={(e) => setQuery(e.target.value)} />
          </div>}
          <div className="transfer-videos-list">
            {loaded === null ? <div className="transfer-video t-sm t-muted">Загружаем таски…</div> : shown.map((t) => {
              const p = picked.has(t.id) ? stats(t.id) : undefined;
              return <div className="transfer-video" key={t.id}>
                <Check checked={picked.has(t.id)} disabled={busy} onChange={(on) => toggle(t.id, on)}>
                  <span className="tm-name" title={t.name}>{t.name}</span>
                </Check>
                <Badge tone={STATUS[t.status].tone}>{STATUS[t.status].label}</Badge>
                {(p || t.target_dataset) && <div className="transfer-video-tags t-xs t-muted">{withSep([
                  p ? frameWord(p.frames) : null,
                  p?.videos ? videoWord(p.videos) : null,
                  p?.accepted ? `${ru(p.accepted)} в датасете` : null,
                  t.target_dataset ? `сдаёт в «${t.target_dataset.name}»` : null,
                ])}</div>}
              </div>;
            })}
          </div>
        </section>

        <Field label="Останется таска" hint={kept ? "Остальные исчезнут, их содержимое перейдёт в неё." : "Исчезнут все выбранные."}>
          {(id) => <Select id={id} full value={kept?.id ?? "new"} onChange={setKeep} label="Какая таска останется"
            options={[...chosen.map((t) => ({ value: t.id, label: t.name, hint: STATUS[t.status].label })),
              { value: "new", label: "Новая таска", hint: `встанет в «${STATUS[status].label}»` }]} />}
        </Field>
        {!kept && <Field label="Название новой таски">
          {(id) => <Input id={id} value={name} maxLength={255} disabled={busy} placeholder={chosen[0]?.name}
            onChange={(e) => setName(e.target.value)} />}
        </Field>}

        <Field label="Новые кадры пойдут в датасет" hint="Сюда уйдут кадры на следующем «Готово».">
          {(id) => <Select id={id} full value={ds} onChange={setDataset} label="Датасет для новых кадров"
            options={[{ value: "new", label: "Новый датасет", hint: "создадим при сдаче" },
              ...datasets.map((d) => ({ value: d.id, label: d.name,
                hint: usedBy(d.id).length ? `сейчас у ${usedBy(d.id).join(", ")}` : frameWord(d.images_count) }))]} />}
        </Field>
        {ds === "new" && <Field label="Название нового датасета">
          {(id) => <Input id={id} value={datasetName} maxLength={255} disabled={busy} placeholder={newName || "Как у таски"}
            onChange={(e) => setDatasetName(e.target.value)} />}
        </Field>}

        {awayCount > 0 && <Field label="Уже принятые кадры"
          hint={`${frameWord(awayCount)} лежат в ${away.length === 1 ? `«${away[0].name}»`
            : away.map((a) => `«${a.name}» · ${ru(a.n)}`).join(", ")}.`}>
          {() => <div className="tm-choice">
            <Radio name="tm-accepted" checked={moveAccepted} disabled={busy} onChange={() => setMoveAccepted(true)}
              title={`Перенести в «${target || "новый датасет"}»`} hint="Всё из этих тасок окажется в одном датасете." />
            <Radio name="tm-accepted" checked={!moveAccepted} disabled={busy} onChange={() => setMoveAccepted(false)}
              title="Оставить, где лежат" hint="Наборы, которые отбирают по датасетам, их не потеряют." />
          </div>}
        </Field>}

        <div className="transfer-summary" aria-live="polite">
          <div><Icon name="merge" /><span className="t-sm">В «{kept?.name || name.trim() || "новую таску"}»</span></div>
          <strong className="t-sm">{preview ? `${frameWord(frames)}, ${videoWord(videos)}` : "…"}</strong>
          <span className="t-xs t-muted">
            {gone.length > 0 && <>Исчезнут {gone.map((t) => `«${t.name}»`).join(", ")}. </>}
            {kept ? `Состояние «${STATUS[kept.status].label}» сохранится.` : `Новая таска встанет в «${STATUS[status].label}».`}
            {" "}Исполнители объединятся. Отменить слияние нельзя.
          </span>
        </div>
      </form>
    </Dialog>
  );
}
