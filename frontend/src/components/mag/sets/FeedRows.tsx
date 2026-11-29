// Строки сборки одной половины: «что кладём → через что пропускаем → сколько выйдет».
// Первая строка заводится сама и значит «всё как есть»; убрать её — способ собрать набор из одних ночных кадров.
// Таги строки «кадры с тагами» — общим выбором тагов (TagPicker): выбранные чипами, остальные в поиске
// с числом кадров. Весь справочник подряд больше не выводится (решение 29.11.2026).

import { Link } from "react-router-dom";
import type { GraphSummary } from "../../../api/aug";
import type { FeedBinding, FeedPreview, FeedRow } from "../../../api/trainsets";
import type { Tag } from "../../../api/tags";
import { Button, Icon, Notice, Pill, Select, cx } from "../../../ui";
import { multOf } from "../../aug/counts";
import { ru } from "../../ru";
import Sep from "../../Sep";
import TagPicker from "../TagPicker";
import { TRAIN, VAL } from "./sets";

const NONE = "none";

export function FeedRows({ code, part, rows, graphs, tags, preview, frames, onChange }: {
  code: string;
  part: "train" | "val";
  rows: FeedRow[];
  graphs: GraphSummary[];
  tags: Tag[];
  /** Числа по привязкам — посчитаны сервером тем же кодом, что соберёт. */
  preview: FeedPreview[];
  /** Кадров в половине после деления. */
  frames: number | null;
  onChange: (next: FeedRow[]) => void;
}) {
  const mine = rows.filter((r) => r.part === part);
  const other = rows.filter((r) => r.part !== part);
  const ready = graphs.filter((g) => g.version_id);

  // Источники графа. У версий до 13.09.2026 их в паспорте нет — источник один, безымянный
  const sourcesOf = (versionId: string | null) =>
    (versionId && graphs.find((g) => g.version_id === versionId)?.stats?.sources) || [];
  const put = (next: FeedRow[]) => onChange([...other, ...next.map((r, i) => ({ ...r, position: i }))]);
  const patch = (index: number, change: Partial<FeedRow>) => put(mine.map((r, i) => (i === index ? { ...r, ...change } : r)));

  function pickGraph(index: number, versionId: string | null) {
    const sources = sourcesOf(versionId);
    const row = mine[index];
    // Привязки переносятся на источники нового графа по порядку: «сюда ночные» не стирается
    const keep = (i: number) => ({ feed: row.bindings[i]?.feed ?? part, tag_ids: row.bindings[i]?.tag_ids ?? [] });
    patch(index, {
      graph_version_id: versionId,
      bindings: sources.length ? sources.map((s, i) => ({ source_node: s.id, ...keep(i) })) : [{ source_node: "", ...keep(0) }],
    });
  }
  const setBinding = (r: number, b: number, change: Partial<FeedBinding>) =>
    patch(r, { bindings: mine[r].bindings.map((x, i) => (i === b ? { ...x, ...change } : x)) });
  const numbers = (position: number, node: string) =>
    preview.find((p) => p.part === part && p.position === position && (p.source_node ?? "") === node);

  const total = preview.filter((p) => p.part === part).reduce((a, p) => a + p.samples, 0);
  const graphOptions = [
    { value: NONE, label: "без графа — как есть" },
    ...ready.map((g) => ({ value: g.version_id as string, label: <>{g.name}<Sep />v{g.version}</>, hint: multOf(g.stats ?? { multiplier: 1 }) })),
  ];
  // val через граф — метрика на выдуманных кадрах: предупреждение прямо в карточке val
  const valGraph = part === "val" && mine.some((r) => r.graph_version_id);

  return (
    <section className={cx("ui-card tw-feeds", valGraph && "warn")} data-part={part}>
      <div className="tw-feeds-h">
        <i style={{ background: part === "train" ? TRAIN : VAL }} />
        <b>{part}</b>
        {frames !== null && <span className="t-sm t-muted">{ru(frames)} кадров после деления</span>}
        <span className="grow" />
        {preview.length > 0 && <span className="t-sm">на выходе <b className="ui-mono">{ru(total)}</b></span>}
      </div>
      {valGraph && (
        <div className="tw-feeds-n">
          <Notice tone="warn">val пойдёт через аугментации: метрика измерит качество на выдуманных кадрах, а не на настоящих. Делайте так, только если точно знаете зачем.</Notice>
        </div>
      )}
      {part === "train" && ready.length === 0 && (
        <p className="tw-note">Графов аугментаций пока нет — кадры пойдут как есть. <Link to="/augment">Собрать граф</Link></p>
      )}
      {mine.map((row, index) => {
        const sources = sourcesOf(row.graph_version_id);
        const many = row.bindings.length > 1;
        return (
          <div className="tw-feed" key={`${part}-${index}`}>
            {row.bindings.map((b, bi) => {
              const got = numbers(row.position, b.source_node);
              return (
                <div className="tw-feed-b" key={bi}>
                  <div className="tw-feed-line">
                    <span className="tw-no ui-mono">{bi === 0 ? index + 1 : ""}</span>
                    <div className="tw-feed-c">
                      {many && sources[bi] && <small>источник «{sources[bi].name}»</small>}
                      <Select label={`Что кладём в ${part}`} full value={b.feed}
                        onChange={(v) => setBinding(index, bi, { feed: v })} options={[
                          { value: "train", label: "train целиком", hint: part === "val" ? "другая половина" : undefined },
                          { value: "val", label: "val целиком", hint: part === "train" ? "другая половина" : undefined },
                          { value: "tags", label: "кадры с тагами", hint: "любой из выбранных" },
                        ]} />
                    </div>
                    <Icon name="forward" className="tw-ar" />
                    {bi === 0 ? (
                      <Select label="Через что пропускаем" full icon={row.graph_version_id ? "workflow" : undefined}
                        value={row.graph_version_id ?? NONE} onChange={(v) => pickGraph(index, v === NONE ? null : v)}
                        options={graphOptions} />
                    ) : <span className="tw-same">тот же граф</span>}
                    <span className="tw-cnt">
                      {got ? <>{ru(got.images)} → <b>{ru(got.samples)}</b>
                        {got.images > 0 && got.samples !== got.images && <span className="t-faint"> ×{(got.samples / got.images).toLocaleString("ru-RU", { maximumFractionDigits: 1 })}</span>}</> : ""}
                    </span>
                    {bi === 0 ? <Button variant="ghost" size="sm" icon="x" aria-label="Убрать строку" onClick={() => put(mine.filter((_, i) => i !== index))} />
                      : <span />}
                  </div>
                  {b.feed === "tags" && (
                    <div className="tw-feed-tags">
                      {tags.length === 0 ? (
                        <span className="t-xs t-faint">В проекте нет тагов — их ставят роликам и кадрам. <Link to={`/projects/${code}/tags`}>Таги проекта</Link></span>
                      ) : (
                        <>
                          <span className="tw-feed-k">любой из</span>
                          <TagPicker code={code} all={tags} value={b.tag_ids} creatable={false} counts need
                            placeholder={b.tag_ids.length ? "ещё таг" : "выбрать таги"}
                            onChange={(ids) => setBinding(index, bi, { tag_ids: ids })} />
                          {!b.tag_ids.length && <span className="tw-feed-need">Выберите хотя бы один таг — иначе строка пустая.</span>}
                        </>
                      )}
                    </div>
                  )}
                  {b.feed !== part && b.feed !== "tags" && (
                    <div className="tw-feed-tags"><Pill tone="warn">Строка кладёт в {part} кадры другой половины — проверка измерит запоминание, а не обобщение.</Pill></div>
                  )}
                </div>
              );
            })}
          </div>
        );
      })}
      {mine.length === 0 && <p className="tw-note warn">Ни одной строки — в {part} не попадёт ни один кадр.</p>}
      <button type="button" className="tw-add" onClick={() => put([...mine, {
        part, position: mine.length, graph_version_id: null, bindings: [{ source_node: "", feed: part, tag_ids: [] }],
      }])}>
        <Icon name="plus" size={14} />{part === "train" ? "Строка: ещё граф или кадры по тагам" : "Строка"}
      </button>
    </section>
  );
}
