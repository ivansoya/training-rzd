"""Исполнитель графа: один кадр входит, несколько образцов выходят.

Единица работы — **один исходный кадр**. Он обходит план в глубину, и образцы
выпадают из «Выходов» по одному; их тут же пишут на диск. В памяти
одновременно живут исходный кадр и до нескольких его производных, а не датасет.

Случайность привязана к кадру, а не к счётчику: полосы разбирают кадры как
придётся, и зерно, зависящее от порядка, дало бы на другой машине другие
картинки при том же числе.

Разделитель по долям заслуживает отдельного слова. Он не бросает жребий: место
образца в очереди берётся из его порядкового номера по последовательности
золотого сечения. Она раскладывает номера по отрезку так, что в отрезок длины
s из N номеров попадает s·N с точностью до единицы — то есть ветка «30 %» из
тысячи получает 300 кадров, а не «примерно триста», и получает их вперемешку,
а не первые триста подряд.
"""
from itertools import zip_longest

from dataprep_svc import albu, registry, shapes, smart_crop, yolo_ops
from dataprep_svc.graph import plan as planlib
from dataprep_svc.graph import rng, schema

# Золотое сечение: классическая последовательность с малым расхождением.
PHI = 0.6180339887498949


class Sample:
    """Кадр и его разметка на любом участке графа.

    ``boxes`` — нормированные YOLO-рамки, ``polys`` — кольца в пикселях
    картинки. Контур едет контуром и в боксовом наборе: рамка из него
    снимается только на выходе (``builder.lines_of``), иначе поворот
    раздувал бы её — у повёрнутой рамки охват шире, чем у повёрнутого
    объекта.

    ``prev`` и ``step`` — родословная: из какого образца получен этот и каким
    шагом (``{"node", "fired"}`` у преобразования, ``{"node", "copy"}`` у
    «Умножения»). Нужна превью: «вход узла» и путь образца читаются по ней, а
    не пересчитываются. Сборке она ничего не стоит — предки и так живут в
    гнёздах ``run_frame`` до конца кадра.
    """

    __slots__ = ("image", "boxes", "polys", "sid", "ordinal", "ops",
                 "prev", "step")

    def __init__(self, image, boxes, polys, sid="", ordinal=0, ops=(),
                 prev=None, step=None):
        self.image = image
        self.boxes = list(boxes)
        self.polys = list(polys)
        self.sid = sid
        self.ordinal = ordinal
        self.ops = tuple(ops)
        self.prev = prev
        self.step = step

    def copy_with(self, image, boxes, polys, sid=None, ordinal=None, op=None,
                  step=None):
        return Sample(
            image,
            boxes,
            polys,
            sid if sid is not None else self.sid,
            ordinal if ordinal is not None else self.ordinal,
            self.ops + ((op,) if op else ()),
            self,
            step,
        )

    @property
    def empty(self):
        return not self.boxes and not self.polys


class Context:
    """Что узлу нужно сверх своего образца.

    ``neighbour(rnd)`` — другой кадр той же выборки как есть, ``Sample`` или
    ``None``: его берут мозаика, mixup и copy-paste (``yolo_ops.py``). Кадр
    выбирается по ``rnd`` узла, поэтому при сборке тот же, что в прошлый раз.
    ``skip`` — операции, которые сейчас пропускают образец как есть: в
    последние эпохи онлайн-обучения так выключается мозаика.
    """

    __slots__ = ("neighbour", "skip")

    def __init__(self, neighbour=None, skip=()):
        self.neighbour = neighbour or (lambda rnd: None)
        self.skip = frozenset(skip)


class Stages:
    """Цепочка узла, в которой есть свои шаги (``yolo_ops.Step``).

    Подряд идущие шаги albumentations собраны в одну ``PolygonCompose``, свои
    — сами по себе. Узел из одних шагов библиотеки сюда не попадает и
    исполняется как до 29.11.2026: тем же объектом и тем же зерном, иначе
    пересборка старого набора дала бы другие картинки.

    ``fanout`` — в цепочке есть шаг, отдающий несколько кадров (умный кроп):
    из узла тогда выходит список образцов, и следующие шаги идут по каждому.
    """

    __slots__ = ("steps", "polygons_ok", "fanout")

    def __init__(self, steps):
        self.steps = steps
        self.polygons_ok = all(getattr(s, "polygons_ok", False) for s in steps)
        self.fanout = any(getattr(s, "fanout", False) for s in steps)


# Кропов с одного образца не больше этого: номер k-го кропа в очереди —
# ordinal · FANOUT + k, и номера разных образцов не сталкиваются.
FANOUT = smart_crop.MAX_CROPS


def place(ordinal) -> float:
    """Место образца в очереди: число в [0, 1) с малым расхождением."""
    return (ordinal * PHI) % 1.0


def ranks(images):
    """Порядковые номера 0..n-1 внутри своего потока: доли держатся только на сплошном ряду."""
    return {img.id: i for i, img in enumerate(sorted(images, key=lambda i: str(i.id)))}


class Compiled:
    """Готовый к исполнению план: узлы, порядок и провода."""

    __slots__ = ("nodes", "edges", "order", "by_id", "out_edges", "in_edges",
                 "min_visibility", "pipelines", "trace")

    def __init__(self, nodes, edges, order, min_visibility, trace=False):
        self.nodes = nodes
        self.edges = edges
        self.order = order
        self.by_id = {n["id"]: n for n in nodes}
        self.out_edges, self.in_edges = {}, {}
        for e in edges:
            self.out_edges.setdefault((e["from"], e["out"]), []).append(e)
            self.in_edges.setdefault((e["to"], e["in"]), []).append(e)
        self.min_visibility = min_visibility
        self.pipelines = {}
        self.trace = trace


def compile_graph(doc, load_version=None, *, min_visibility=0.15, trace=False):
    """Разложить граф в план и заранее собрать все преобразования.

    Преобразования собираются один раз на сборку, а не на каждый кадр: сборка
    объекта albumentations стоит микросекунды против миллисекунд самой работы,
    но на сотне тысяч кадров и микросекунды складываются в минуты.

    ``trace`` — записывать, какие трансформы сработали. Только для превью:
    albumentations кладёт в запись и карту шума размером с кадр.
    """
    load_version = load_version or (lambda *_: None)
    nodes, edges = planlib.expand(doc, load_version)
    order = planlib.topo(nodes, edges)
    compiled = Compiled(nodes, edges, order, min_visibility, trace)

    def library(run):
        return albu.compose(run, with_boxes=True, min_visibility=min_visibility,
                            trace=trace)

    for node in nodes:
        ops = _ops_of(node)
        if not ops:
            continue
        if not any(yolo_ops.owns(o["op"]) for o in ops):
            compiled.pipelines[node["id"]] = library(ops)
            continue
        steps, run = [], []
        for o in ops:
            if not yolo_ops.owns(o["op"]):
                run.append(o)
                continue
            if run:
                steps.append(library(run))
                run = []
            steps.append(yolo_ops.Step(o["op"], o.get("args"), o.get("chance", 1.0)))
        if run:
            steps.append(library(run))
        compiled.pipelines[node["id"]] = Stages(steps)
    return compiled


def online_problems(doc, load_version=None, *, polygons):
    """Почему граф нельзя применять онлайн, на каждом кадре каждой эпохи.

    Пусто — можно. Правила: ровно один «Источник» (в загрузчике обучения кадр
    один, и вливать его некуда, кроме как в него); все узлы собираются; при
    контурах — каждый узел переносит их точно; при рамках — нет copy-paste,
    ему нечем вырезать; нет умного кропа — он только для сборки набора.
    """
    try:
        nodes, edges = planlib.expand(doc, load_version or (lambda *_: None))
    except schema.GraphError as exc:
        return [str(exc)]
    out = []
    sources = sum(1 for n in nodes if n.get("type") == "source")
    if sources != 1:
        out.append("Онлайн подходит только граф с одним «Источником», "
                   f"а у этого их {sources}.")
    try:
        compiled = compile_graph({"nodes": nodes, "edges": edges})
    except (ValueError, schema.GraphError) as exc:
        return out + [str(exc)]
    for node in nodes:
        pipeline = compiled.pipelines.get(node["id"])
        if pipeline is None:
            continue
        if polygons and not getattr(pipeline, "polygons_ok", False):
            out.append(f"Узел {node_label(node)} не умеет точно переносить контуры.")
        if not polygons and any(o["op"] == "YoloCopyPaste" for o in _ops_of(node)):
            out.append(f"Узел {node_label(node)} вырезает объекты по контуру, "
                       "а в наборе рамки.")
        if any(o["op"] == smart_crop.OP for o in _ops_of(node)):
            # Решение 29.11.2026: загрузчик отдаёт кадр, уже уменьшенный до
            # imgsz, — окно в пикселях вырезало бы там другую сцену.
            out.append(f"Узел {node_label(node)} — умный кроп — только для сборки "
                       "набора: онлайн кадр уже уменьшен до imgsz, и окно "
                       "в пикселях вырезало бы не то.")
    return out


def node_label(node):
    """Узел словами человека: подпись, а без неё — русские имена его операций."""
    params = node.get("params") or {}
    if params.get("label"):
        return f"«{params['label']}»"
    names = [registry.BY_OP.get(o["op"], {}).get("name", o["op"]) for o in _ops_of(node)]
    return "«" + " → ".join(names) + "»" if names else schema.node_title(node)


def _ops_of(node):
    """Список трансформов узла. У «Аугментации» один, у «Потока» цепочка."""
    params = node.get("params") or {}
    if node["type"] == "aug":
        if not params.get("op"):
            return []
        return [{
            "op": params["op"],
            "args": params.get("args") or {},
            "chance": params.get("chance", 1.0),
        }]
    if node["type"] == "flow":
        return [
            {
                "op": o.get("op"),
                "args": o.get("args") or {},
                "chance": o.get("chance", 1.0),
            }
            for o in (params.get("ops") or []) if o.get("op")
        ]
    return []


# --------------------------------------------------------------------------- #
# Применение аугментации к одному образцу
# --------------------------------------------------------------------------- #
def apply(compiled, node, sample, seed, ctx=None):
    """Прогнать образец через узел. ``None`` — от разметки ничего не осталось.

    Контуры едут вершинами: каждый геометрический шаг переносит их своей
    матрицей и подрезает краем кадра, цветовой их не трогает — см. шапку
    ``shapes.py``. Объект, от которого после узла осталось меньше
    ``min_visibility`` набора, выпадает.

    ``ctx`` — соседи и выключенные операции для своих узлов (``Context``).

    Узел, из которого выходит несколько образцов (умный кроп), — через
    ``apply_all``: здесь ему нечего вернуть одним образцом.
    """
    pipeline = compiled.pipelines.get(node["id"])
    if pipeline is None:
        return sample
    if sample.polys and not getattr(pipeline, "polygons_ok", False):
        raise ValueError(
            f"Узел {node_label(node)} не умеет точно переносить контуры."
        )
    if isinstance(pipeline, Stages):
        if pipeline.fanout:
            raise ValueError(f"Узел {node_label(node)} выдаёт несколько образцов: apply_all.")
        return _apply_stages(compiled, node, pipeline, sample, seed, ctx)[0]

    albu.seed_compose(pipeline, seed)

    payload = {
        "image": sample.image,
        "bboxes": [b[1:] for b in sample.boxes],
        "class_labels": [b[0] for b in sample.boxes],
    }
    if sample.polys:
        payload["polygons"] = shapes.wrap(sample.polys)

    done = pipeline(**payload)

    # albumentations отдаёт метки float: без int в файл ушло бы «6.0».
    boxes = [
        (int(cls), *tuple(box))
        for cls, box in zip(done.get("class_labels", []), done.get("bboxes", []))
    ]
    polys = shapes.finish(done.get("polygons") or [], compiled.min_visibility)

    # Без записи (сборка) — ``None``: «не знаю», а не «ничего не сработало».
    applied = done.get("applied_transforms")
    fired = None if applied is None else [name for name, _ in applied]
    return sample.copy_with(
        done["image"], boxes, polys, op=(node.get("params") or {}).get("op"),
        step={"node": node["id"], "fired": fired},
    )


def apply_all(compiled, node, sample, seed, ctx=None):
    """Все образцы, которые узел делает из одного: список, обычно из одного.

    Больше одного — у узла с умным кропом: кропов столько, сколько нужно,
    чтобы охватить все объекты кадра. Они получают свои номера
    ``<sid>.c<k>``, и имена файлов в наборе не сталкиваются."""
    pipeline = compiled.pipelines.get(node["id"])
    if not isinstance(pipeline, Stages) or not pipeline.fanout:
        return [apply(compiled, node, sample, seed, ctx)]
    if sample.polys and not pipeline.polygons_ok:
        raise ValueError(
            f"Узел {node_label(node)} не умеет точно переносить контуры."
        )
    return _apply_stages(compiled, node, pipeline, sample, seed, ctx)


def _apply_stages(compiled, node, pipeline, sample, seed, ctx):
    """Узел со своими шагами: шаг за шагом, объекты-контуры — насквозь.

    Зерно первого шага — зерно узла, следующих — производное от него и номера
    шага: так шаги не крутят одну и ту же случайность. Порог видимости
    проверяется один раз, в конце, по произведению долей всех шагов — как у
    цепочки albumentations.

    Шаг умного кропа разветвляет цепочку: дальше каждый кроп идёт сам. Первый
    кадр в ряду берёт зерно шага, остальные — производное от него и своего
    номера, иначе все кропы получили бы одинаковый цвет и шум. Цепочка без
    такого шага — один кадр с теми же зёрнами, что до 29.11.2026.
    Возвращает список образцов.
    """
    trace = compiled.trace
    frames = [(yolo_ops.frame_of(sample), [] if trace else None)]
    for k, step in enumerate(pipeline.steps):
        sub = seed if k == 0 else rng.node_seed(seed, "stage", k)
        nxt = []
        for j, (frame, fired) in enumerate(frames):
            own = sub if j == 0 else rng.node_seed(sub, "crop", j)
            if isinstance(step, yolo_ops.Step):
                got, did = step(frame, own, ctx, compiled.min_visibility)
                for one in (got if isinstance(got, list) else [got]):
                    nxt.append((one, None if fired is None
                                else fired + ([step.op] if did else [])))
                continue
            albu.seed_compose(step, own)
            payload = {
                "image": frame.image,
                "bboxes": [b[1:] for b in frame.boxes],
                "class_labels": [b[0] for b in frame.boxes],
            }
            if frame.shapes:
                payload["polygons"] = frame.shapes
            done = step(**payload)
            applied = done.get("applied_transforms")
            nxt.append((yolo_ops.Frame(
                done["image"],
                [(int(c), *tuple(b)) for c, b in zip(done.get("class_labels", []),
                                                     done.get("bboxes", []))],
                done.get("polygons") or [],
            ), None if fired is None else fired + [name for name, _ in applied or ()]))
        frames = nxt
    op = (node.get("params") or {}).get("op")
    out = []
    for m, (frame, fired) in enumerate(frames):
        polys = shapes.finish(frame.shapes, compiled.min_visibility)
        step = {"node": node["id"], "fired": fired}
        sid = ordinal = None
        if pipeline.fanout:
            step["crop"] = m
            sid, ordinal = f"{sample.sid}.c{m}", sample.ordinal * FANOUT + m
        out.append(sample.copy_with(frame.image, frame.boxes, polys, sid=sid,
                                    ordinal=ordinal, op=op, step=step))
    return out


# --------------------------------------------------------------------------- #
# Обход плана одним кадром
# --------------------------------------------------------------------------- #
def run_frame(compiled, sample, set_seed, image_id, *, source=None, on_drop=None,
              peek=None, feed=None, ctx=None):
    """Все образцы, которые даст этот кадр. Возвращает [(узел-выход, образец)].

    ``on_drop(node_id, reason)`` зовётся, когда образец потерял всю разметку и
    дальше не идёт. Молчаливая потеря трети набора — ровно то, что находят
    через месяц по странным метрикам, поэтому считать её надо поимённо.

    ``source`` — в какой именно «Источник» влить кадр. У графа их бывает
    несколько, и каждый получает свои кадры: ночные в один, дневные в другой.
    Без этого довода кадр входил бы во все сразу и выходил бы столько раз,
    сколько у графа источников. Пусто — влить во все: так живёт граф с
    единственным источником, а таких большинство.

    ``peek`` — словарь, в который лягут образцы на всех гнёздах: превью
    смотрит, что вышло из любого узла, а не только из «Выхода».

    ``feed`` — такт: ``{источник: образец}``, по своему кадру в каждый
    источник сразу. Нужен «Слиянию сеткой»: его входы бывают от разных
    источников, и в прогоне «один кадр — один источник» они ни разу не
    оказались бы заполнены вместе. С ``feed`` доводы ``sample`` и ``source``
    не читаются; ``image_id`` тогда — номер такта.

    ``ctx`` — соседние кадры и выключенные операции для своих узлов, см.
    ``Context``. Без него мозаика сшивает сам кадр, mixup не срабатывает.
    """
    frame = rng.frame_seed(set_seed, image_id)
    at_port = {} if peek is None else peek   # (node_id, port) -> [Sample]
    results = []

    for node_id in compiled.order:
        node = compiled.by_id[node_id]
        kind = node["type"]
        ins, outs = schema.ports(node)

        if kind in schema.SOURCES:
            if feed is not None:
                got = feed.get(node_id)
                at_port[(node_id, "out")] = [got] if got is not None else []
            else:
                at_port[(node_id, "out")] = (
                    [sample] if source is None or node_id == source else []
                )
            continue

        if kind == "mosaic":
            from dataprep_svc import mosaic

            # По короткому входу: k-я сетка берёт k-й образец с каждого входа,
            # лишнее с богатых входов в этом такте отбрасывается. Копить его до
            # следующего такта нельзя — при ×3 на одном входе очередь росла
            # бы без конца.
            lanes = [
                [item
                 for e in compiled.in_edges.get((node_id, name), ())
                 for item in at_port.get((e["from"], e["out"]), ())]
                for name in ins
            ]
            n = min((len(lane) for lane in lanes), default=0)
            at_port[(node_id, "out")] = [
                mosaic.compose(node, [lane[k] for lane in lanes], k)
                for k in range(n)
            ]
            continue

        arriving = []
        for name in ins:
            for e in compiled.in_edges.get((node_id, name), ()):
                arriving.extend(at_port.get((e["from"], e["out"]), ()))

        if kind == "output":
            for item in arriving:
                results.append((node_id, item))
            continue

        if kind == "multiply":
            times = schema.times(node)
            made = []
            for item in arriving:
                for k in range(times):
                    made.append(item.copy_with(
                        item.image, item.boxes, item.polys,
                        sid=f"{item.sid}.{k}",
                        ordinal=item.ordinal * times + k,
                        step={"node": node_id, "copy": k},
                    ))
            at_port[(node_id, "out")] = made
            continue

        if kind in ("split_share", "split_prob"):
            w = schema.weights(node)
            total = sum(w)
            buckets = {f"o{i}": [] for i in range(len(w))}
            for item in arriving:
                if kind == "split_share":
                    point = place(item.ordinal) * total
                else:
                    seed = rng.node_seed(frame, node_id, item.sid)
                    point = (seed % (1 << 32)) / float(1 << 32) * total
                running, chosen = 0.0, len(w) - 1
                for i, weight in enumerate(w):
                    running += weight
                    if point < running:
                        chosen = i
                        break
                buckets[f"o{chosen}"].append(item)
            for port, items in buckets.items():
                at_port[(node_id, port)] = items
            continue

        if kind == "order":
            # Строго ветка за веткой: сперва весь первый вход, потом второй.
            # Это и есть его единственное отличие от «Слияния» — на состав
            # набора оно не влияет, а на порядок записи файлов влияет.
            at_port[(node_id, "out")] = arriving
            continue

        if kind == "merge":
            # Вперемешку, по кругу. Разница с «Порядком» не косметическая:
            # сборку могут прервать, и тогда в наборе окажутся обе ветки, а не
            # одна целиком и от второй ничего.
            lanes = [
                at_port.get((e["from"], e["out"]), ())
                for name in ins
                for e in compiled.in_edges.get((node_id, name), ())
            ]
            mixed = []
            for row in zip_longest(*lanes):
                mixed.extend(item for item in row if item is not None)
            at_port[(node_id, "out")] = mixed
            continue

        made = []
        for item in arriving:
            seed = rng.node_seed(frame, node_id, item.sid)
            for got in apply_all(compiled, node, item, seed, ctx):
                # Пустой образец — потеря только если на входе разметка была:
                # кадр-фон пуст по замыслу и идёт дальше как есть.
                if got is None or (got.empty and not item.empty):
                    if on_drop is not None:
                        on_drop(node_id, "разметка не пережила преобразование")
                    continue
                made.append(got)
        at_port[(node_id, "out")] = made

    return results
