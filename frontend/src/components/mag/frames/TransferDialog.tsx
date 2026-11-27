import { useEffect, useState } from "react";
import { datasetUsage, mergeDatasets, moveDatasetImages } from "../../../api/datasets";
import type { DatasetUsage } from "../../../api/datasets";
import { Button, Check, Dialog, Field, Notice, Pill, Select } from "../../../ui";
import { count, plural } from "../../ru";

const quoted = (names: string[]) => names.map((n) => `«${n}»`).join(", ");

/** Слияние датасета незакрытых тасок (решение 27.11.2026): таски не мешают, но меняют приёмник —
 *  это называем до действия и просим подтвердить. */
function MergeTasksWarning({ tasks, source, target, agreed, onAgree, disabled }: {
  tasks: DatasetUsage["tasks"];
  source: string;
  target: string | undefined;
  agreed: boolean;
  onAgree: (v: boolean) => void;
  disabled: boolean;
}) {
  const feeding = tasks.filter((t) => t.target).map((t) => t.name);
  const other = tasks.filter((t) => !t.target).map((t) => t.name);
  const into = target ? `«${target}»` : "выбранный датасет";
  return (
    <Notice tone="warn">
      <p>
        {plural(tasks.length, "Датасет использует незакрытая таска", "Датасет используют незакрытые таски", "Датасет используют незакрытые таски")}.
        {" "}Их принятые кадры перейдут из «{source}» в {into} вместе с разметкой.
      </p>
      {feeding.length > 0 && <p>
        {plural(feeding.length, "Таска", "Таски", "Таски")} {quoted(feeding)}{" "}
        {plural(feeding.length, "будет", "будут", "будут")} сдавать новые кадры в {into}.
      </p>}
      {other.length > 0 && <p>
        {quoted(other)} — {plural(other.length, "правит", "правят", "правят")} кадры этого датасета; правки лягут на те же кадры в {into}.
      </p>}
      <p>Отменить слияние нельзя.</p>
      <Check checked={agreed} onChange={onAgree} disabled={disabled}>
        Понимаю, что {plural(tasks.length, "таска переключится", "таски переключатся", "таски переключатся")} на {into}
      </Check>
    </Notice>
  );
}

export function TransferDialog({ code, source, datasets, ids, onClose, onDone }: {
  code: string;
  source: { id: string; name: string };
  datasets: { id: string; name: string }[];
  /** null — весь датасет; иначе выбранные кадры. */
  ids: string[] | null;
  onClose: () => void;
  onDone: (moved: number, target: string) => void | Promise<void>;
}) {
  const merge = ids === null;
  const [target, setTarget] = useState<string | undefined>();
  const [usage, setUsage] = useState<DatasetUsage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const options = datasets.filter((d) => d.id !== source.id).map((d) => ({ value: d.id, label: d.name }));
  useEffect(() => {
    if (!merge) return;
    let alive = true;
    datasetUsage(code, source.id).then((u) => { if (alive) setUsage(u); })
      .catch((e) => { if (alive) setError((e as Error).message); });
    return () => { alive = false; };
  }, [code, source.id, merge]);

  // Несобранные наборы держат датасет; незакрытые таски — нет, но слияние меняет их работу
  const held = !!usage && usage.unbuilt_sets.length > 0;
  const tasks = merge ? usage?.tasks ?? [] : [];
  const [agreed, setAgreed] = useState(false);
  const blocked = merge && (!usage || held || (tasks.length > 0 && !agreed));
  const targetName = options.find((o) => o.value === target)?.label;
  const act = async () => {
    if (!target || busy || blocked) return;
    setBusy(true);
    setError(null);
    try {
      const result = merge ? await mergeDatasets(code, source.id, target)
        : await moveDatasetImages(code, source.id, target, ids);
      await onDone(result.moved, target);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };
  const amount = merge ? usage?.images : ids.length;
  return (
    <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose(); }}
      title={merge ? "Слить датасеты" : "Перенести кадры"} width={460}
      desc={merge ? `Все кадры из «${source.name}» перейдут в выбранный датасет. Исходный датасет будет удалён.`
        : `${count(amount ?? 0, "кадр", "кадра", "кадров")} из «${source.name}» ${plural(amount ?? 0, "перейдёт", "перейдут", "перейдут")} в выбранный датасет вместе с разметкой.`}
      footer={<>
        <Button variant="ghost" disabled={busy} onClick={onClose}>Отмена</Button>
        <Button variant="primary" disabled={!target || busy || blocked} onClick={() => void act()}>
          {busy ? "Переносим…" : merge ? "Слить датасеты" : "Перенести кадры"}
        </Button>
      </>}>
      <Field label="Датасет назначения">
        {(id) => <Select id={id} label="Датасет назначения" full value={target} onChange={setTarget}
          placeholder={options.length ? "Выберите датасет" : "Других датасетов нет"} options={options} disabled={!options.length || busy} />}
      </Field>
      {merge && usage && <p className="t-sm t-muted">К переносу: {count(usage.images, "кадр", "кадра", "кадров")} с разметкой и тегами.</p>}
      {tasks.length > 0 && <MergeTasksWarning tasks={tasks} source={source.name} target={targetName}
        agreed={agreed} onAgree={setAgreed} disabled={busy} />}
      {usage && usage.unbuilt_sets.length > 0 && <Pill tone="warn">Датасет выбран в несобранных наборах: {usage.unbuilt_sets.join(", ")}. Измените их отбор.</Pill>}
      {error && <Notice tone="error">{error}</Notice>}
    </Dialog>
  );
}
