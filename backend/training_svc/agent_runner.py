"""Прогон агента по блокам таски — своим процессом под сторожем хода (`supervise`).

Раньше — нитью воркера: «падать нечему, кроме сети». 21.10.2026 прогон повис на
закрытии ролика (PyAV/GIL) и остановил весь воркер; процесс стоит секунд на импорт torch.

Что пишется в базу — по решению владельца:

* только кадры `new`: размеченные, фоновые, отложенные и забракованные —
  это уже решение человека, агент их не трогает;
* на кадре заменяются только непроверенные рамки ЭТОГО агента (любой его
  версии); рамки человека и проверенные рамки остаются, а находки, повторяющие
  их, отбрасываются (`agent_graph.drop_known`); с непроверенными рамками других
  агентов находка спорит по NMS — остаётся уверенная (`agent_graph.settle_agents`);
* новые рамки встают на проверку, кадр остаётся `new` — размеченным его
  делает человек, подтвердив кадр;
* автор рамки — владелец агента, `agent_version_id` — версия прогона;
* только на видеокарте: не дали карту — ждём, не влезет никогда — ошибка
  (решение 09.10.2026). Целиком не влезает, а по блокам да — модели грузятся
  по очереди на пачку кадров (`agent_memory`).

Каждый кадр — своя транзакция, и статус кадра перечитывается под замком:
человек мог открыть и сохранить кадр, пока агент шёл к нему.
"""
import ctypes
import fcntl
import functools
import gc
import logging
import math
import os
import threading
import time
from contextlib import contextmanager

from sqlalchemy import or_, select, text, update
from sqlalchemy.exc import OperationalError

from common import (
    agent_graph, agent_memory, agent_parallel, config, gpu, gpu_peak, live, settings, shapes, task_frames, task_rights, video_frames,
    video_tracks,
)
from common.db import SessionLocal
from common.models import (
    AgentRun, AgentWeights, Annotation, AugGraph, AugGraphVersion, GpuDevice, GpuLease, Image,
    Task, TaskVideo, VideoAnnotation, VideoScout, utcnow,
)
from training_svc import supervise

log = logging.getLogger("training")

# Прикидки памяти — `common.agent_memory`; по факту диспетчер запомнит свой замер.
# Веса YOLOE-26 и кодировщик промтов лежат в образе (training_svc/fetch_yoloe.py).
YOLOE_DIR = os.environ.get("YOLOE_DIR", "/opt/yoloe")
# SAM 3 в ultralytics растягивает кадр в квадрат входа (644 или 1008) без сохранения
# пропорций, поэтому `_sam3` ужимает длинную сторону и добивает до квадрата сам.
NOTIFY_EVERY = 1.0

# Файл и конфиг — как у полуавтомата (autolabel_svc/runners/sam2_runner.py);
# веса лежат там же на томе, так что скачанное одним годится другому.
# Качаем с HuggingFace, а не с CDN Meta: тот на этой сети отдаёт 15 КБ и
# молчит (см. training_svc/embed.py).
SAM_FILES = {
    "sam2.1_hiera_tiny": ("sam2.1_hiera_tiny.pt", "configs/sam2.1/sam2.1_hiera_t.yaml", "tiny"),
    "sam2.1_hiera_small": ("sam2.1_hiera_small.pt", "configs/sam2.1/sam2.1_hiera_s.yaml", "small"),
    "sam2.1_hiera_base_plus": ("sam2.1_hiera_base_plus.pt", "configs/sam2.1/sam2.1_hiera_b+.yaml", "base-plus"),
    "sam2.1_hiera_large": ("sam2.1_hiera_large.pt", "configs/sam2.1/sam2.1_hiera_l.yaml", "large"),
}


class Stopped(Exception):
    """Прогон сняли кнопкой."""


# Прогоны, которые сейчас ведут потоки этого процесса: строка не меняет статус
# до брони карты, и без этого два потока пула взяли бы один прогон.
_taken: set = set()
_taken_lock = threading.Lock()


def candidates(db):
    """Прогоны, которым пора идти, — все по очереди, а не два самых ранних:
    пока те ждали карту, третий не пробовался и при свободной третьей карте."""
    with _taken_lock:
        taken = set(_taken)
    ids = db.execute(select(AgentRun.id).where(AgentRun.status.in_(("queued", "waiting_gpu")), AgentRun.is_group.is_(False))
                     .order_by(AgentRun.created_at)).scalars().all()
    return [i for i in ids if i not in taken]


def claim(db, run_id, worker_id):
    with _taken_lock:
        if run_id in _taken:
            return None
        run = db.execute(select(AgentRun).where(
            AgentRun.id == run_id, AgentRun.status.in_(("queued", "waiting_gpu")), AgentRun.is_group.is_(False))
            .with_for_update(skip_locked=True)).scalar_one_or_none()
        if run is None:
            db.rollback()
            return None
        run.worker_id = worker_id
        _taken.add(run.id)
        db.commit()
    return run


def release(run_id):
    with _taken_lock:
        _taken.discard(run_id)


def running():
    with _taken_lock:
        return len(_taken)


ORPHAN_TEXT = "Прерван: воркер обучения перезапущен или не отвечал."


def reap_orphans(db, worker_id, fresh_start=False):
    """Закрыть прогоны «идёт», которые никто не ведёт.

    Признак жизни — бронь карты: её продлевают и пульс загрузки моделей, и шаг
    хода. Истекла — ведущего нет. На старте свои прогоны закрываются сразу."""
    closed = 0
    for run in db.execute(select(AgentRun).where(AgentRun.status == "running", AgentRun.is_group.is_(False))).scalars().all():
        with _taken_lock:
            if run.id in _taken:
                continue
        lease = db.get(GpuLease, run.gpu_lease_id) if run.gpu_lease_id else None
        alive = lease is not None and lease.status in gpu.ACTIVE
        if alive and not (fresh_start and run.worker_id == worker_id):
            continue
        log.warning("прогон агента %s без исполнителя", run.id)
        if alive:
            gpu.cancel(db, lease.id, ORPHAN_TEXT)
        _retry_or_fail(db, run, ORPHAN_TEXT)
        closed += 1
    # Ребёнок мог записать итог и упасть до обновления группы.
    for parent_id in db.execute(select(AgentRun.id).where(AgentRun.is_group.is_(True), AgentRun.status.in_(agent_parallel.ACTIVE))).scalars():
        agent_parallel.sync(db, parent_id)
    return closed


RETRIES = 1  # решение 21.10.2026: один повтор с места остановки, дальше — ошибка с местом


def _retry_or_fail(db, run, text):
    """Процесс прогона пропал — сторож снял, воркер перезапущен. Прогон встаёт в очередь
    и продолжает с курсора; второй раз — ошибка с роликом и кадром."""
    stats = dict(run.stats or {})
    if stats.get("retries", 0) >= RETRIES:
        _finish(db, run, "error", f"{text} Повтор с места остановки тоже не дошёл: {_where(db, run)}.")
        return
    stats["retries"] = stats.get("retries", 0) + 1
    run.stats, run.status, run.queue_reason = stats, "queued", None
    db.commit()
    agent_parallel.sync(db, run.parent_id)
    live.notify(db, "agent", run.id, run.project_id, s="queued")
    log.warning("прогон %s: %s — повтор с места остановки (%s)", run.id, text, _where(db, run))


def _where(db, run):
    """Где встал прогон: человеку — имя кадра или ролик и кадр."""
    cursor = (run.stats or {}).get("cursor")
    if not cursor:
        return "в самом начале"
    if (run.params.get("mode") or "frames") == "frames":
        return f"после кадра «{cursor[0]}»"
    videos = run.params.get("videos") or []
    pos, frame = cursor
    video = db.get(TaskVideo, _uuid(videos[pos])) if pos < len(videos) else None
    name = video.file_name if video is not None else "?"
    return f"ролик «{name}», после кадра {frame}" if frame >= 0 else f"в начале ролика «{name}»"


def frames(db, run):
    """Кадры прогона [(id, имя)]: новые, из выбранных блоков. Порядок — (имя, id) по всем блокам сразу:
    по нему курсор продолжения после сбоя, а склейка блоков по очереди его ломала."""
    assignment = run.params.get("assignment")
    if assignment is not None:
        return db.execute(select(Image.id, Image.file_name).where(Image.task_id == run.task_id,
            Image.id.in_([_uuid(i) for i in assignment.get("images", [])]))
            .order_by(Image.file_name, Image.id)).all()
    found = {}
    for source in run.params.get("sources") or []:
        clause = task_frames.source_clause(run.task_id, source)
        q = select(Image.id, Image.file_name).where(Image.task_id == run.task_id,
                                                   Image.task_status == "new")
        if clause is not None:
            q = q.where(clause)
        found.update(db.execute(q).all())
    return sorted(found.items(), key=lambda pair: (pair[1], str(pair[0])))


def _largest(db, run, mode):
    """(ширина, высота) самого крупного кадра этого прогона или None — по нему виды тайлов в подписи
    замера (решение 11.10.2026). Именно его кадров, а не всей таски: замер на мелких лёг бы под подпись крупных."""
    if run.parent_id:
        run = db.get(AgentRun, run.parent_id)
    if mode == "frames":
        clauses = [task_frames.source_clause(run.task_id, s) for s in run.params.get("sources") or []]
        q = select(Image.width, Image.height).where(Image.task_id == run.task_id, Image.task_status == "new",
                                                   Image.width > 0, Image.height > 0)
        if clauses and all(c is not None for c in clauses):  # «in» сравнивал бы выражения через ==
            q = q.where(or_(*clauses))
    else:
        ids = [_uuid(v) for v in run.params.get("videos") or []]
        q = select(TaskVideo.width, TaskVideo.height).where(TaskVideo.id.in_(ids), TaskVideo.width > 0,
                                                           TaskVideo.height > 0)
    return max(db.execute(q.distinct()).all(), key=lambda s: s[0] * s[1], default=None)


def _finish(db, run, status, error=None):
    run.status = status
    run.error = error
    run.finished_at = utcnow()
    db.commit()
    agent_parallel.sync(db, run.parent_id)
    live.notify(db, "agent", run.id, run.project_id, s=status)


def prepare(db, run):
    """Всё до карты: версия, проверка графа, вердикт и бронь — в нити очереди.

    Возвращает то, что нужно нити прогона, — или None: прогон закончен (ошибка,
    снят) или ждёт карту. Целиком на одну карту не влезает, а блоками по картам
    да — блоки едут на разные карты одной группой броней (решения 10.10.2026)."""
    if run.cancel_requested:
        if run.gpu_lease_id:
            gpu.cancel(db, run.gpu_lease_id, "Снято автором")
        _finish(db, run, "stopped")
        return None
    version = db.get(AugGraphVersion, run.version_id) if run.version_id else None
    if version is None:
        _finish(db, run, "error", "Версии агента больше нет.")
        return None
    # `prepare` отдаёт копию: зажатые в пределы числа не уйдут обратно в версию.
    doc = agent_graph.prepare(version.doc)
    from training_svc import examples

    # Образцы — с полки владельца агента: подключённого к проекту агента
    # запускает не только он. Владелец удалён — наборы ищутся просто по id.
    graph = db.get(AugGraph, version.graph_id)
    owner = graph.owner_id if graph is not None else None
    sets = examples.rows_for(db, owner, doc)
    try:
        # Версия уже сохранена — старые числа вне пределов зажимаем, а не отвергаем.
        order = agent_graph.check(doc, sam3=config.sam3_ready(), clamp=True,
                                  examples={k: r.status == "ready" for k, r in sets.items()})
    except agent_graph.AgentGraphError as exc:
        _finish(db, run, "error", str(exc))
        return None

    weights = {}
    for node in (n for n in doc["nodes"] if n["type"] == "net"):
        row = db.get(AgentWeights, _uuid(node["params"].get("weights")))
        if row is None:
            _finish(db, run, "error", f"{agent_graph.title(node)}: весов нет на полке.")
            return None
        weights[node["id"]] = row

    mode = run.params.get("mode") or "frames"
    scout = mode == "scout"
    # Человек разрешил процессор в окне при запуске (решение 11.10.2026): ни вердикта, ни карты —
    # прогон ждёт место процессора, считает в fp32 и замера памяти не пишет.
    cpu = run.params.get("device") == "cpu"
    cards = [] if cpu else gpu.cards(db)
    size = _largest(db, run, mode) if any((n.get("params") or {}).get("tiles") for n in doc["nodes"]) else None
    resource = agent_parallel.memory(db, doc, cards, scout, size)
    mem = resource["mem"]
    if cpu:
        sig, total, sequential, split, parts = None, 0, False, False, [0]
    else:
        sig, total, verdict = resource["sig"], resource["total"], resource["verdict"]
        if verdict["state"] == agent_memory.NEVER:
            if run.gpu_lease_id:
                gpu.cancel(db, run.gpu_lease_id, verdict["reason"])
            _finish(db, run, "error", verdict["reason"])
            return None
        sequential, split, parts = resource["sequential"], resource["split"], resource["parts"]
    agent_memory.fix_words(doc, mem["words"])
    # Бронь из очереди переиспользуем: новая на каждой попытке обнуляла бы место
    # в очереди и «сколько ждёт».
    lease = db.get(GpuLease, run.gpu_lease_id) if run.gpu_lease_id else None
    same = (lease is not None and bool(lease.on_cpu) == cpu
            and [p.want_mb for p in gpu.group_of(db, lease)] == parts)
    if lease is not None and lease.status == "queued" and same:
        gpu.beat(db, lease.id)
        gpu.try_grant(db, lease.id)
        db.refresh(lease)
    elif lease is None or lease.status != "held" or not same:
        if lease is not None and lease.status in gpu.ACTIVE:
            gpu.cancel(db, lease.id, "Новая попытка")
        if cpu:
            lease = gpu.request_cpu(db, holder="training", kind="agent", ref_id=run.id, project_id=run.project_id,
                                    user_id=run.created_by, priority=35, title="Агент разметки")
        elif split:
            lease = gpu.request_group(
                db, holder="training", kind="agent", parts=parts, spread=False,
                labels=[u["label"] for u in mem["units"]], ref_id=run.id, project_id=run.project_id,
                user_id=run.created_by, priority=35, title="Агент разметки")
        else:
            lease = gpu.request(
                db, holder="training", kind="agent", want_mb=parts[0], ref_id=run.id,
                project_id=run.project_id, user_id=run.created_by, priority=35,
                allow_cpu=False, title="Агент разметки")
    if lease.status == "denied":
        _finish(db, run, "error", lease.reason or "Видеокарту не дали.")
        return None
    if lease.status != "held":
        changed = run.status != "waiting_gpu" or run.queue_reason != lease.reason
        run.status = "waiting_gpu"
        run.queue_reason = lease.reason
        run.gpu_lease_id = lease.id
        db.commit()
        agent_parallel.sync(db, run.parent_id)
        if changed:
            live.notify(db, "agent", run.id, run.project_id, s="waiting_gpu")
        return None

    held = gpu.group_of(db, lease)
    indices = gpu.group_indices(db, lease)
    named = [db.get(GpuDevice, p.device_id) for p in held]
    # Что прогон занял — для журнала агентов проекта; ход пишет счётчики рядом.
    info = {"card": "процессор" if cpu else named[0].name if named[0] else None, "want_mb": sum(parts),
            "sequential": sequential, "words": mem["words"] or None, "waited_s": _waited(lease),
            "cards": sorted({d.device_index for d in named if d is not None}), "cpu": cpu}
    run.status = "running"
    run.gpu_lease_id = lease.id
    run.queue_reason = None
    run.started_at = run.started_at or utcnow()
    # Курсор и счёт повтора — не затирать; `since` — точка отсчёта скорости этого (пере)запуска.
    run.stats = {**(run.stats or {}), "res": info, "since": [utcnow().isoformat(), run.processed or 0]}
    db.commit()
    agent_parallel.sync(db, run.parent_id)
    live.notify(db, "agent", run.id, run.project_id, s="running")
    # Блок → карта: при дележе — карта его части, иначе все на одной.
    return {"doc": doc, "order": order, "units": mem["units"], "sig": sig, "want": sum(parts),
            "context": 0 if cpu else gpu.CONTEXT_MB * len(parts),
            "lease_id": lease.id, "sequential": sequential, "mode": mode, "owner": owner, "info": info,
            "weights": {nid: row.id for nid, row in weights.items()},
            "unit_index": {u["key"]: indices[i if split else 0] for i, u in enumerate(mem["units"])},
            "first": indices[0], "cpu": cpu}


def run_held(db, run_id, ctx):
    """Прогон на выданных картах — в своей нити и со своей сессией."""
    from training_svc import examples

    run = db.get(AgentRun, run_id)
    doc, mode, info, want = ctx["doc"], ctx["mode"], ctx["info"], ctx["want"]
    peak, shared = 0, False
    tick = work = None
    try:
        weights = {nid: db.get(AgentWeights, wid) for nid, wid in ctx["weights"].items()}
        sets = examples.rows_for(db, ctx["owner"], doc)
        cpu = ctx.get("cpu", False)
        devices = {key: _device(index, cpu) for key, index in ctx["unit_index"].items()}
        _device(ctx["first"], cpu)  # текущая карта нити — первая из брони
        tick = _ticker(db, run, ctx["lease_id"], [] if cpu else sorted(set(devices.values()), key=str), info)
        work = _Work(doc, ctx["order"], ctx["units"], weights, sets, devices, ctx["lease_id"], ctx["sequential"], tick)
        mapping = run.params.get("mapping") or {}
        while True:
            tick.check()
            if run.parent_id and agent_parallel.take(db, run) is None:
                tick.check()
                break
            if run.parent_id and mode == "scout" and not (run.stats or {}).get("cursor"):
                # Разведка сохраняет находки целым роликом: после сбоя пересчитывает только его.
                run.processed = run.stats.get("item_start", 0)
                run.stats = {**run.stats, **run.stats.get("item_stats", {})}
                db.commit()
            ids = frames(db, run) if mode == "frames" else None
            plan = _video_plan(db, run, mode) if ids is None else None
            if not run.parent_id:
                run.total = len(ids) if ids is not None else sum(len(f) for _, f in plan)
            if plan is not None:
                have = {str(v.id): len(f) for v, f in plan}
                run.stats = {**(run.stats or {}), "plan": [have.get(str(v), 0) for v in run.params.get("videos") or []]}
            db.commit()
            if ids is not None:
                _frames(db, run, ids, work, mapping, tick)
            else:
                _videos(db, run, mode, plan, work, mapping, tick)
            if not run.parent_id:
                break
            agent_parallel.complete(db, run)
        peak, shared = tick.peak(), tick.shared()
        _finish(db, run, "done")
    except Stopped:
        _finish(db, run, "stopped")
    except Exception as exc:  # noqa: BLE001 — человеку нужен текст, а не трасса
        log.exception("прогон агента %s не удался", run_id)
        db.rollback()
        message = str(exc)[:500]
        if _is_oom(exc):
            # Оценка соврала — следующий запуск попросит больше, а не упадёт так же.
            # Контекст в замер не идёт: его прибавит следующий запуск.
            peak = max(tick.peak() if tick else 0, int((want - ctx.get("context", 0)) * 1.25))
            message = (f"Не хватило памяти карты{' ' + info['card'] if info['card'] else ''}: "
                       f"просили {_gb(want)}. Следующий запуск попросит {_gb(peak)}.")
        _finish(db, run, "error", message)
    finally:
        if tick is not None:
            tick.close()
        # Модели прогона — до кэша torch и до брони: живыми они оставались за процессом (на voran 2,8 ГБ
        # без единой брони), а бронь уже отдавала их память следующему (замер 11.10.2026).
        work = None
        _free()
        if peak:
            # После OOM `shared` ложно: подъём ×1,25 обязан лечь и поверх одиночного замера.
            gpu.remember(db, "agent", ctx["sig"], peak, shared=shared)
        gpu.release(db, ctx["lease_id"], peak_mb=peak or None)


def child_run(run_id, ctx):
    """Прогон в своём процессе (`supervise.Child`)."""
    db = SessionLocal()
    try:
        run_held(db, run_id, ctx)
    finally:
        db.close()


def after_child(db, run_id, lease_id, *, hung_s=None, exitcode=None, error=None):
    """Процесс прогона кончился. Сам закрыл прогон — делать нечего; нет — его убили или он упал."""
    gpu.release(db, lease_id)  # убитый не отпустил; повторный release ничего не делает
    run = db.get(AgentRun, run_id)
    if run is None or run.status != "running":
        if run is not None:
            agent_parallel.sync(db, run.parent_id)
        return
    if run.cancel_requested:
        _finish(db, run, "stopped")
    elif hung_s is not None:
        _retry_or_fail(db, run, f"Прогон замолчал на {hung_s} с — снят сторожем.")
    else:
        _retry_or_fail(db, run, error or f"Процесс прогона упал (код {exitcode}).")


def _gb(mb):
    return f"{mb / 1024:.1f} ГБ".replace(".", ",")


def _waited(lease):
    """Сколько прогон ждал карту, секунд: от постановки брони до выдачи."""
    if lease.granted_at is None or lease.created_at is None:
        return None
    return max(0, int((lease.granted_at - lease.created_at).total_seconds()))


def _is_oom(exc):
    return type(exc).__name__ == "OutOfMemoryError" or "out of memory" in str(exc).lower()


def _device(index, cpu=False):
    """Карта брони для torch в этой нити; `cpu` — прогон, которому разрешили процессор.

    Только объектом `torch.device`: ultralytics 8.4 на строку «1» или «cuda:1»
    переписывает CUDA_VISIBLE_DEVICES на весь процесс и всё равно отдаёт
    cuda:0. `set_device` — для кода, который берёт «текущую» карту нити."""
    import torch

    if index is None:
        if cpu:
            return torch.device("cpu")
        raise RuntimeError("Бронь без видеокарты: на процессоре агент считает, только если это разрешили при запуске.")
    torch.cuda.set_device(index)
    return torch.device(f"cuda:{index}")


class _Work:
    """Как прогон считает кадры: целиком — все модели в памяти, — или поочерёдно:
    кадры копятся пачкой, и модели грузятся по одному блоку `agent_memory` на пачку.
    `devices` — карта или {ключ блока: карта}: поделённый агент держит блоки на разных картах."""

    def __init__(self, doc, order, units, weights, sets, devices, lease_id, sequential, tick):
        self.doc, self.order, self.units = doc, order, units
        self.weights, self.sets = weights, sets
        self.devices = devices if isinstance(devices, dict) else {u["key"]: devices for u in units}
        # По узлу — карта его блока: между блоками по проводам идут числа, а не тензоры.
        self.device = {nid: self.devices[u["key"]] for u in units for nid in u["nodes"]}
        self.lease_id, self.sequential, self.tick = lease_id, sequential, tick
        self.byid = {n["id"]: n for n in doc["nodes"]}
        self.buffer = []
        self.models = None

    def frame(self, key, path, picture, name, segment, handle, trace=None):
        """Посчитать кадр и отдать находки в `handle(key, found)`; поочерёдно —
        позже, на `flush` пачки. `segment=False` — разведка: SAM не грузится.
        `trace` — словарь превью: вход и выход каждого узла."""
        if not self.sequential:
            if self.models is None:
                self.models = self._load([u for u in self.units if segment or u["kind"] != "sam"])
            predict, seg = frame_fns(path, name, self.models, self.weights, self.device,
                                     picture=picture, contour=segment)
            handle(key, agent_graph.run(self.doc, predict, self.order, seg if segment else None, trace))
            return
        self.buffer.append((key, path, picture, name, segment, handle, trace))
        if len(self.buffer) >= agent_memory.SEQ_BATCH:
            self.flush()

    def flush(self):
        items, self.buffer = self.buffer, []
        if not items:
            return
        cache = [{} for _ in items]
        for unit in (u for u in self.units if u["kind"] != "sam"):
            self.tick.check()
            models = self._load([unit])
            for i, (_key, path, picture, name, segment, _handle, _trace) in enumerate(items):
                predict, _ = frame_fns(path, name, models, self.weights, self.device,
                                       picture=picture, contour=segment)
                for nid in unit["nodes"]:
                    cache[i][nid] = predict(self.byid[nid])
            self.tick.measure()
            del models
            _free()
        need_sam = any(item[4] for item in items)
        sams = self._load([u for u in self.units if u["kind"] == "sam"]) if need_sam else {}
        try:
            for i, (key, path, picture, name, segment, handle, trace) in enumerate(items):
                _, seg = frame_fns(path, name, sams, self.weights, self.device, picture=picture, contour=segment)
                found = agent_graph.run(self.doc, lambda node, c=cache[i]: c[node["id"]], self.order,
                                        seg if segment else None, trace)
                handle(key, found)
        finally:
            del sams
            _free()

    def _load(self, units):
        """Модели блоков: {узел сети или «Сети по тексту»: модель, имя SAM: предиктор}.
        Узлы SAM 3 одного блока делят одну модель — у них разные только промты."""
        out = {}
        with _beating(self.lease_id), supervise.loading():
            for unit in units:
                device = self.devices[unit["key"]]
                if unit["kind"] == "net":
                    out.update(_load({nid: self.weights[nid] for nid in unit["nodes"]}))
                elif unit["kind"] in ("yoloe", "sam3"):
                    shared = {}
                    for nid in unit["nodes"]:
                        out[nid] = load_text(self.byid[nid], device, self.sets, shared)
                elif unit["kind"] == "sam":
                    for nid in unit["nodes"]:
                        name = (self.byid[nid].get("params") or {}).get("model") or agent_graph.SAM_DEFAULTS["model"]
                        if name not in out:
                            out[name] = _load_sam(name, device)
        self.tick.measure()
        return out


def _frames(db, run, ids, work, mapping, tick):
    """Кадры таски. Модель считает без замка: держать строку кадра секунды значило
    бы стопорить запись человека и ловить взаимную блокировку. Писать — под замком
    и только если кадр за это время не тронули (статус и версия разметки прежние)."""
    seen = {}
    prev = {k: v for k, v in (run.stats or {}).items() if k != "res"}
    stats = {"boxes": 0, "frames": 0, **prev}

    def handle(image_id, found):
        proposed_empty = False
        image = db.execute(select(Image).where(Image.id == image_id).with_for_update()).scalar_one_or_none()
        if image is None or image.task_status != "new" or image.annotations_rev != seen[image_id][0]:
            db.rollback()
            put = 0
        else:
            put = _write(db, run, image, found, mapping, propose_empty=True)
            proposed_empty = image.agent_empty
        stats["boxes"] += put
        stats["frames"] += bool(put or proposed_empty)
        # Только здесь: поочерёдно кадры ждут пачку, и курсор не должен обогнать непосчитанные.
        stats["cursor"] = [seen[image_id][1], str(image_id)]
        tick(dict(stats))

    for image_id, _name in agent_graph.frames_left(ids, prev.get("cursor")):
        image = db.get(Image, image_id)
        if image is None or image.task_status != "new":
            db.rollback()
            tick(dict(stats))
            continue
        seen[image_id] = (image.annotations_rev, image.file_name)
        path, name = os.path.join(config.DATA_DIR, image.file_path), image.file_name
        db.rollback()
        work.frame(image_id, path, None, name, True, handle)
    work.flush()


def frame_fns(path, file_name, models, weights, device, picture=None, contour=True):
    """(predict, segment) для одного кадра — их зовёт `agent_graph.run`.

    Общие у прогона и превью: превью обязано показывать ровно то, что ляжет
    в разметку. `models` — {узел сети или «Сети по тексту»: модель, имя SAM:
    предиктор}, `weights` — {узел сети: строка полки}. `picture` — кадр ролика,
    уже распакованный декодером (PIL, RGB); тогда `path` не читается.
    `contour=False` — разведка: контур SAM 3 и seg-сети ей не нужен, отдаём только рамку.
    `device` — карта или {узел: карта} у агента, поделённого по картам."""
    frame = []
    on = device.get if isinstance(device, dict) else (lambda _nid: device)

    def predict(node):
        import cv2
        import numpy as np

        if not frame:
            got = (np.ascontiguousarray(np.asarray(picture.convert("RGB"))[:, :, ::-1])
                   if picture is not None else cv2.imread(path))
            if got is None:
                raise RuntimeError(f"Кадр не читается: {file_name}")
            frame.append(got)
        pixels = frame[0]
        params = node.get("params") or {}
        text = node["type"] == "text"
        h, w = pixels.shape[:2]

        def crop(view):
            x0, y0, x1, y1 = view
            return np.ascontiguousarray(pixels[y0:y1, x0:x1])

        if text:
            rows = agent_graph.text_rows(node)
            if agent_graph.text_model(params) == "sam3":
                whole = (0, 0, w, h)
                return agent_graph.detect(
                    params, w, h, agent_graph.tile_side(node),
                    lambda views: [_sam3(models[node["id"]], crop(v), rows, node, contour, grow=v != whole)
                                   for v in views])
            side = int(agent_graph.num(params.get("imgsz"), agent_graph.TEXT_IMGSZ))
            # Модель идёт с самым низким порогом строк, каждую дорезает `run`.
            conf = agent_graph.min_conf(node)
        else:
            side = int(agent_graph.num(params.get("imgsz"), weights[node["id"]].imgsz or 640))
            # Не `or`: уверенность 0 — это «всё подряд», а `0 or 0,25` молча
            # превращал её в умолчание (замер: 0 давал те же 15 рамок, что 0,25).
            conf = agent_graph.num(params.get("conf"), 0.25)

        # fp16 — только на карте: на процессоре половинная точность медленнее или не работает вовсе.
        half = text and agent_graph.text_half(params) and getattr(on(node["id"]), "type", "cuda") != "cpu"

        model = models[node["id"]]
        # Своя seg-сеть — контур из её маски, своим предиктором (`box_masks`); YOLOE «Сети по тексту» — рамки.
        boxed = contour and not text and getattr(model, "task", None) == "segment"
        if boxed and not isinstance(model.predictor, _box_masks_predictor()):
            model.predictor = None   # ultralytics берёт класс предиктора, только когда создаёт его

        def infer(views):
            # IoU не передаём: встроенный NMS у yolo11 и v8 работает со своим
            # мягким 0,7, у yolo26 его нет вовсе. Строже — узел «NMS» в графе.
            # Тайл другого размера ultralytics сам растянет или ужмёт до входа.
            try:
                results = model.predict(
                    [crop(v) for v in views], verbose=False, device=on(node["id"]), conf=conf,
                    # ultralytics требует кратность шагу сети — 32.
                    imgsz=max(32, round(side / 32) * 32), **({"quantize": 16} if half else {}),
                    **({"predictor": _box_masks_predictor()} if boxed else {}),
                )
            except RuntimeError as e:
                if half and ("Half" in str(e) or "dtype" in str(e)):
                    raise RuntimeError(f"{agent_graph.title(node)}: YOLOE в fp16 не работает с этой версией "
                                       f"ultralytics — переключите «Точность» узла на fp32.") from e
                raise
            out = []
            for r in results:
                found = [(c, p, x1, y1, x2 - x1, y2 - y1) for c, p, (x1, y1, x2, y2) in zip(
                    r.boxes.cls.tolist(), r.boxes.conf.tolist(), r.boxes.xyxy.tolist())]
                if boxed:
                    # Маска уже в пикселях кадра и только по рамке: перевода разрешения нет, сдвиг — угол рамки.
                    found = [(*f, agent_graph.text_outline(f[2:], m, f[1], params, 1, (-x0, -y0)) if m.size else None)
                             for f, (x0, y0, m) in zip(found, r.box_masks)]
                out.append(found)
            return out

        found = agent_graph.detect(params, w, h, agent_graph.tile_side(node, side), infer)
        # У YOLOE номер класса — место промта среди включённых, а таблица узла
        # считает строки вместе с выключенными.
        return [(rows[c][0], *rest) for c, *rest in found] if text else found

    encoded = set()

    def segment(node, box):
        import numpy as np

        name = (node.get("params") or {}).get("model") or agent_graph.SAM_DEFAULTS["model"]
        predictor = models[name]
        # Кодировщик кадра — дорогая часть; считаем его один раз на кадр и
        # модель, а рамки декодируются за миллисекунды.
        if name not in encoded:
            if picture is not None:
                predictor.set_image(np.array(picture.convert("RGB")))
            else:
                from PIL import Image as PilImage
                with PilImage.open(path) as img:
                    predictor.set_image(np.array(img.convert("RGB")))
            encoded.add(name)
        x, y, w, h = box
        masks, scores, _ = predictor.predict(
            box=np.array([x, y, x + w, y + h], dtype=np.float32), multimask_output=True)
        return masks, scores

    return predict, segment


class Sam3Text:
    """SAM 3 узла: предиктор и образцы коллажа для каждой строки-образцов."""

    def __init__(self, predictor, crops):
        self.predictor = predictor
        self.crops = crops   # {id набора: examples.Crops}


def _sam3(model, pixels, rows, node, contour, grow=False):
    """«Сеть по тексту» на SAM 3: [(строка, уверенность, x, y, w, h, контур)].

    Слова — порциями (на 1008 по 4: память растёт с каждым). Каждая строка-образцы —
    свои вызовы с коллажем: SAM 3 берёт рамки-образцы только на том же кадре, поэтому
    над кадром кладутся ряды вырезок по 6, а находки ниже рядов — это находки в кадре
    (FSS-SAM3). Второй ряд — в тот же проход, если влезает; дальше — ещё проходы.
    `pixels` — кадр или тайл; `grow` — тайл меньше входа растянуть до него."""
    import numpy as np

    from common import agent_examples as ax

    params = node.get("params") or {}
    side = agent_graph.sam3_side(params)
    predictor = model.predictor
    predictor.args.conf = agent_graph.min_conf(node)
    h, w = pixels.shape[:2]
    out = []

    def collect(r, k, top, row_of):
        found = []
        if r.boxes is None or not len(r.boxes):
            return found
        # Маска нужна и разведке: рамка SAM 3 короче его маски, и рамку
        # находки даёт маска (см. `agent_graph.text_outline`).
        masks = r.masks.data.cpu().numpy() if r.masks is not None else None
        cut = round(top * k)
        for j, (c, p, (x1, y1, x2, y2)) in enumerate(zip(
                r.boxes.cls.tolist(), r.boxes.conf.tolist(), r.boxes.xyxy.tolist())):
            y1, y2 = y1 / k - top, y2 / k - top
            if ax.in_rows(y1, y2):
                continue
            y1 = max(0.0, y1)
            box = (x1 / k, y1, (x2 - x1) / k, y2 - y1)
            shape = (agent_graph.text_outline(box, masks[j][cut:], p, params, k)
                     if masks is not None else None)
            if shape:
                box = shape["box"]
            found.append((row_of(c), p, *box, shape if contour else None))
        return found

    def shrink(image):
        return ax.model_square(image, side, grow)

    words = [(i, r) for i, r in rows if not agent_graph.is_examples(r)]
    if words:
        small, k = shrink(pixels)
        predictor.set_image(small)
        per = agent_graph.sam3_words_per_call(params)
        for at in range(0, len(words), per):
            part = words[at:at + per]
            out += collect(predictor(text=[str(r["prompt"]).strip() for _, r in part])[0], k, 0,
                           lambda c, part=part: part[int(c)][0])
    for i, r in rows:
        if not agent_graph.is_examples(r):
            continue
        crops = [c for c in model.crops[str(r["set"])].for_view(w) if c[0] is not None]
        plan = ax.collage_passes(len(crops), w, h)
        found = []
        for chunk in plan:
            strip, boxes = ax.collage_strip(crops, chunk, w)
            top = strip.shape[0]
            small, k = shrink(np.vstack([strip, pixels]))
            predictor.set_image(small)
            found += collect(predictor(bboxes=np.array(boxes, np.float32) * k, labels=np.ones(len(boxes)))[0],
                             k, top, lambda _c, row=i: row)
        # Проходы смотрят на один кадр: дубль одного предмета гасим, остаётся уверенный.
        out += _merge_passes(found) if len(plan) > 1 else found
    return out


def _merge_passes(found, threshold=agent_graph.NMS_IOU):
    kept = []
    for det in sorted(found, key=lambda d: -d[1]):
        if all(agent_graph.iou(det[2:6], k[2:6]) < threshold for k in kept):
            kept.append(det)
    return kept


def load_text(node, device, sets=None, shared=None):
    """Модель «Сети по тексту»: YOLOE с вшитыми классами — векторы слов и
    средние векторы наборов образцов по порядку строк, — или SAM 3 с
    вырезками коллажа. `sets` — {id набора: строка agent_examples}.
    `shared` — {вход: предиктор SAM 3}: узлы SAM 3 на одном входе делят модель
    (3,45 ГБ весов), своё у каждого — только промты и вырезки."""
    from training_svc import examples

    params = node.get("params") or {}
    model = agent_graph.text_model(params)
    sets = sets or {}
    missing = [s for _, s in agent_graph.text_sets(node) if s not in sets]
    if missing:
        raise RuntimeError("Набора образцов нет на полке владельца агента.")
    if model == "sam3":
        if not config.sam3_ready():
            raise RuntimeError(f"Нет весов SAM 3: положите sam3.pt в {config.SAM3_WEIGHTS}.")
        side = agent_graph.sam3_side(params)
        predictor = (shared or {}).get(side)
        if predictor is None:
            # На процессоре — fp32 и без ужимания: половинная точность там не работает.
            on_cpu = getattr(device, "type", "cuda") == "cpu"
            predictor = sam3_predictor_class(on_cpu)(overrides=dict(
                task="segment", mode="predict", model=config.SAM3_WEIGHTS, save=False, verbose=False,
                imgsz=side, quantize=32 if on_cpu else 16, device=device))
            with _sam3_build():
                predictor.setup_model(verbose=False)  # сразу, а не на первом кадре: под замком
                _trim()
            if shared is not None:
                shared[side] = predictor
        return Sam3Text(predictor, {s: examples.Crops(sets[s]) for _, s in agent_graph.text_sets(node)})

    import torch
    from ultralytics import YOLOE
    from ultralytics.nn.text_model import MobileCLIPTS

    if agent_graph.text_half(params):
        _half_masks()
    yoloe = YOLOE(os.path.join(YOLOE_DIR, f"yoloe-26{model}-seg.pt"))
    rows = agent_graph.text_rows(node)
    words = [str(r["prompt"]).strip() for _, r in rows if not agent_graph.is_examples(r)]
    text = {}
    if words:
        # Кодировщик нужен один раз — перевести промты в векторы. Сам ultralytics
        # ищет его файл по имени в текущей папке, поэтому даём его сами, на
        # процессоре, и потом выбрасываем: держать 254 МБ ради готовых векторов незачем.
        yoloe.model.clip_model = MobileCLIPTS(torch.device("cpu"),
                                              weight=os.path.join(YOLOE_DIR, "mobileclip2_b.ts"))
        pe = yoloe.model.get_text_pe(words, cache_clip_model=True)[0].float()
        del yoloe.model.clip_model
        text = dict(zip(words, pe))
    names, vectors = [], []
    for _, r in rows:
        if agent_graph.is_examples(r):
            names.append(f"examples:{r['set']}")
            vectors.append(torch.from_numpy(examples.mean_vector(sets[str(r["set"])], model)))
        else:
            names.append(str(r["prompt"]).strip())
            vectors.append(text[names[-1]])
    yoloe.set_classes(names, torch.stack(vectors)[None])
    return yoloe


def _half_masks():
    """Заплатка ultralytics 8.4: у YOLOE-seg в fp16 протомаски float, а коэффициенты half —
    matmul в `process_mask` падает. Переименуют функцию — fp16-узел упадёт с понятным текстом."""
    from ultralytics.utils import ops

    original = getattr(ops, "process_mask", None)
    if original is None or getattr(original, "half_safe", False):
        return

    def process_mask(protos, masks_in, *args, **kwargs):
        return original(protos.float(), masks_in.float(), *args, **kwargs)

    process_mask.half_safe = True
    ops.process_mask = process_mask


@functools.cache
def _box_masks_predictor():
    """Предиктор seg-весов «Сети»: у результата `box_masks` — маска каждой находки по её рамке.

    Обычные маски ultralytics режутся рамкой по сетке протомасок (¼ входа) и отдаются в разрешении
    входа — на кадре 3040 это уступы вдоль рамки и лесенка по 3 px (AGENT-SEG-MASKRES, 30.11.2026:
    IoU с ручными полигонами 0,685 против 0,748 у масок в разрешении кадра). `retina_masks` дал бы
    разрешение кадра, но держит N×H×W на весь кадр; здесь — те же числа только по пикселям рамок."""
    from ultralytics.engine.results import Results
    from ultralytics.models.yolo.segment import SegmentationPredictor
    from ultralytics.utils import ops

    class BoxMasks(SegmentationPredictor):
        def construct_result(self, pred, img, orig_img, img_path, proto):
            pred[:, :4] = ops.scale_boxes(img.shape[2:], pred[:, :4], orig_img.shape)
            result = Results(orig_img, path=img_path, names=self.model.names, boxes=pred[:, :6])
            result.box_masks = box_masks(proto, pred[:, 6:], pred[:, :4], orig_img.shape[:2])
            return result

    return BoxMasks


def box_masks(protos, coefs, boxes, shape):
    """[(x0, y0, маска uint8 рамки)] в пикселях кадра (h, w) — числа `ops.process_mask_native`:
    протомаски без полей входа (как `scale_masks`), билинейно до кадра, порог 0, рамкой как `crop_mask`
    (столбцы x1 ≤ r < x2). Билинейное растяжение — `grid_sample` по центрам пикселей рамки."""
    import numpy as np
    import torch
    import torch.nn.functional as F

    c, mh, mw = protos.shape
    h, w = shape
    gain = min(mh / h, mw / w)
    pw, ph = (mw - round(w * gain)) / 2, (mh - round(h * gain)) / 2
    inner = protos.float()[:, round(ph - 0.1):mh - round(ph + 0.1), round(pw - 0.1):mw - round(pw + 0.1)]
    out = []
    for coef, (bx1, by1, bx2, by2) in zip(coefs.float(), boxes.tolist()):
        x0, x1 = (min(w, max(0, math.ceil(v))) for v in (bx1, bx2))
        y0, y1 = (min(h, max(0, math.ceil(v))) for v in (by1, by2))
        if x1 <= x0 or y1 <= y0:
            out.append((x0, y0, np.zeros((0, 0), np.uint8)))
            continue
        logits = (coef @ inner.reshape(c, -1)).view(1, 1, *inner.shape[1:])
        gx = (torch.arange(x0, x1, device=logits.device, dtype=torch.float32) + 0.5) / w * 2 - 1
        gy = (torch.arange(y0, y1, device=logits.device, dtype=torch.float32) + 0.5) / h * 2 - 1
        grid = torch.stack(torch.meshgrid(gx, gy, indexing="xy"), -1)[None]
        got = F.grid_sample(logits, grid, mode="bilinear", padding_mode="border", align_corners=False)[0, 0]
        out.append((x0, y0, (got > 0).to(torch.uint8).cpu().numpy()))
    return out


def sam3_predictor_class(on_cpu=False):
    """Предиктор SAM 3: с настройкой «ужимать до карты» модель становится fp16 ещё на
    процессоре — иначе ultralytics везёт на карту fp32-копию (пик 3,24 ГБ вместо 1,64).
    `on_cpu` — прогон считает на процессоре: там модель остаётся fp32."""
    from ultralytics.models.sam import SAM3SemanticPredictor

    if on_cpu or not settings.get_fresh(settings.SAM3_CPU_HALF):
        return SAM3SemanticPredictor

    class CpuHalf(SAM3SemanticPredictor):
        def get_model(self):
            return super().get_model().half()

    return CpuHalf


def text_key(node):
    """Чем отличаются загруженные модели узла: у YOLOE классы вшиты в веса,
    у SAM 3 — вырезки коллажа."""
    params = node.get("params") or {}
    model = agent_graph.text_model(params)
    sets = tuple(s for _, s in agent_graph.text_sets(node))
    if model == "sam3":
        return (model, agent_graph.sam3_side(params), *sets)
    return (model, agent_graph.text_half(params), *(p for _, p in agent_graph.text_prompts(node)), *sets)


def _own_versions(db, version_id):
    """Версии того же агента: перезапуск после правки заменяет и рамки прежних версий."""
    graph_id = db.execute(select(AugGraphVersion.graph_id).where(AugGraphVersion.id == version_id)).scalar()
    return select(AugGraphVersion.id).where(AugGraphVersion.graph_id == graph_id)


def _settle(db, model, rows, found, mapping):
    """Находки против того, что лежит на кадре: повторы рамок человека и
    проверенных отбрасываются; с непроверенными рамками других агентов — NMS,
    вытесненные удаляются."""
    known = [(a.class_id, agent_graph.geometry_box(a.ann_type, a.geometry)) for a in rows if not a.pending]
    others = [(a.id, a.class_id, agent_graph.geometry_box(a.ann_type, a.geometry),
               (a.attributes or {}).get("conf") or 0) for a in rows if a.pending]
    found = agent_graph.drop_known(found, [k for k in known if k[1]], mapping)
    found, gone = agent_graph.settle_agents(found, [o for o in others if o[2]], mapping)
    if gone:
        db.execute(model.__table__.delete().where(model.id.in_(gone)))
    return found


def _write(db, run, image, found, mapping, *, propose_empty=False):
    """Находки агента на кадр. Кадр таски, на котором после записи ничего нет, —
    предложение «пустой»: человек подтверждает его или размечает сам (`agent_empty`)."""
    db.execute(
        Annotation.__table__.delete().where(
            Annotation.image_id == image.id, Annotation.pending.is_(True),
            Annotation.agent_version_id.in_(_own_versions(db, run.version_id)))
    )
    rows = db.execute(select(Annotation).where(Annotation.image_id == image.id)).scalars().all()
    found = _settle(db, Annotation, rows, found, mapping)
    put = 0
    for det in found:
        class_id = mapping.get(det["cls"])
        if not class_id:
            continue  # класс агента сопоставлен с «не размечать»
        x, y, w, h = det["box"]
        wire = ({"kind": "polygon", "parts": det["parts"]} if det.get("parts")
                else {"kind": "bbox", "x": x, "y": y, "w": w, "h": h})
        parsed = shapes.from_wire(wire, image.width or 0, image.height or 0)
        if parsed is None:
            continue
        ann_type, geometry, area = parsed
        attributes = {"conf": round(float(det["conf"]), 3)}
        if "sam" in det:
            attributes["sam"] = det["sam"]
        db.add(Annotation(
            image_id=image.id, class_id=_uuid(class_id), ann_type=ann_type,
            geometry=geometry, area=area, source="model", pending=True,
            attributes=attributes,
            agent_version_id=run.version_id, created_by=run.created_by,
        ))
        put += 1
    # Пусто — и когда модель ничего не нашла, и когда все находки отсеялись (класс
    # «не размечать», негодная фигура): иначе кадр выглядел бы нетронутым агентом.
    if put:
        image.agent_empty = False
    elif propose_empty and image.task_status == "new" and db.scalar(
            select(Annotation.id).where(Annotation.image_id == image.id).limit(1)) is None:
        image.agent_empty = True
    # Открытый у человека редактор увидит 409, а не перезапишет рамки агента молча.
    image.annotations_rev += 1
    db.commit()
    return put


def _ticker(db, run, lease_id, devices=(), info=None):
    """Шаг хода: +1 кадр, статистика, отмена кнопкой, пульс брони и живой связи.

    Заодно держит пик своей памяти на каждой карте прогона — см. `common.gpu_peak`.
    `info` — что прогон занял (карты, память, режим), лежит рядом в `stats.res`."""
    last = [0.0]
    # Своя память — прирост от этого уровня: соседний прогон или превью в
    # том же процессе не должны попадать в замер (раньше 6740 вместо 3900).
    watches = [gpu_peak.REGISTRY.watch(d, _allocated_mb(d)) for d in devices]

    def measure():
        for watch in watches:
            watch.measure()

    def check():
        # Поочерёдно модели грузятся минутами — отмена и пульс между блоками.
        db.refresh(run)
        if run.cancel_requested:
            raise Stopped()
        gpu.beat(db, lease_id)

    def tick(stats):
        supervise.step()
        measure()
        db.refresh(run)
        if run.cancel_requested:
            raise Stopped()
        # Пропущенные между курсором и сбоем после повтора считаются ещё раз — счёт не выше итога.
        run.processed = min(run.processed + 1, run.total or run.processed + 1)
        run.stats = {**stats, "res": info} if info else stats
        run.lease_until = utcnow()
        db.commit()
        now = time.monotonic()
        if now - last[0] >= NOTIFY_EVERY:
            gpu.beat(db, lease_id)
            agent_parallel.sync(db, run.parent_id)
            live.notify(db, "agent", run.id, run.project_id, n=run.processed)
            last[0] = now

    def close():
        for watch in watches:
            watch.close()

    # Запас 15 %: allocated не видит кэш распределителя. Блоки на разных картах —
    # сумма: столько же агент держал бы на одной.
    tick.peak = lambda: int(sum(w.top for w in watches) * 1.15)
    tick.shared = lambda: any(w.shared for w in watches)
    tick.measure = measure
    tick.close = close
    tick.check = check
    return tick


# --------------------------------------------------------------------------- #
# Ролики: разметка каждого N-го кадра и разведка
#
# Решения владельца (24.09.2026). Разметка — одиночные рамки в
# `video_annotations` на каждый N-й кадр, кроме кадров, где уже поработал
# человек; повторный прогон заменяет только нетронутые рамки агентов. Разведка
# — информация, а не разметка: где и что нашлось, участки по классам агента,
# SAM не участвует. Кадры достаёт тот же декодер, что и сдача таски
# (`common.video_frames`): номер кадра обязан совпасть до единицы.
# --------------------------------------------------------------------------- #
def _last_frame(video):
    if video.frame_count:
        return max(0, int(video.frame_count) - 1)
    if video.duration_ms and video.fps:
        return max(0, video_tracks.ms_to_frame(video.duration_ms, video.fps) - 1)
    raise RuntimeError(f"У ролика «{video.file_name}» неизвестна длина — кадры не пересчитать.")


def _video_plan(db, run, mode):
    """[(ролик, [кадры])] в порядке, заданном при запуске."""
    step = int(run.params.get("step") or agent_graph.VIDEO_STEP)
    out = []
    for vid in run.params.get("videos") or []:
        video = db.get(TaskVideo, _uuid(vid))
        if video is None or video.task_id != run.task_id:
            continue
        last = _last_frame(video)
        assignment = run.params.get("assignment")
        every = assignment["wanted"] if assignment and "wanted" in assignment else agent_graph.sampled(last, step)
        if mode == "annotate":
            tracks, singles = task_frames.video_payload(db, video)
            busy = video_tracks.human_frames(tracks, singles, video.empty_frames, every)
            every = [f for f in every if f not in busy]
        out.append((video, every))
    return out


def _videos(db, run, mode, plan, work, mapping, tick):
    step = int(run.params.get("step") or agent_graph.VIDEO_STEP)
    gap_s = float(run.params.get("gap") if run.params.get("gap") is not None else agent_graph.SCOUT_GAP_S)
    version = db.get(AugGraphVersion, run.version_id)
    graph = db.get(AugGraph, version.graph_id) if version else None
    prev = {k: v for k, v in (run.stats or {}).items() if k != "res"}
    stats = {"videos": 0, "boxes": 0, "frames": 0, **prev}
    # Курсор — [номер ролика в params.videos, последний посчитанный кадр]; -1 — ролик не начат.
    order = {str(v): i for i, v in enumerate(run.params.get("videos") or [])}
    for video, wanted in plan:
        pos = order[str(video.id)]
        todo = agent_graph.video_left(prev.get("cursor"), pos, wanted)
        if todo is None:
            continue  # пройден до сбоя вместе с уборкой
        hits, seen = {}, {}

        def handle(frame_no, found, video=video, hits=hits, seen=seen, pos=pos):
            if mode == "annotate":
                put = _write_video(db, run, video, frame_no, found, mapping)
                stats["boxes"] += put
                stats["frames"] += bool(put)
                # Разведка курсора внутри ролика не держит: её находки копятся до конца ролика.
                stats["cursor"] = [pos, frame_no]
            else:
                seen[str(frame_no)] = [[d["cls"], round(d["conf"], 3), *[round(v, 1) for v in d["box"]]]
                                       for d in found]
                if found:
                    hits[frame_no] = {d["cls"] for d in found}
                    stats["frames"] += 1
            tick(dict(stats))

        def on_frame(frame_no, _time_ms, picture, video=video, handle=handle):
            work.frame(frame_no, None, picture, f"{video.file_name} #{frame_no}", mode == "annotate", handle)

        try:
            if todo:
                # Номера — по таблице кадров ролика, как у разметки и закрытия.
                video_frames.extract_frames(os.path.join(config.DATA_DIR, video.file_path), todo,
                                            on_frame, pts=video_frames.unpack_pts(video.frame_index),
                                            alive=supervise.touch)
            # Поочерёдно хвост ролика ещё в пачке — досчитать до итогов ролика.
            work.flush()
            if mode == "annotate":
                # Ролик пройден целиком: прежние рамки этого агента вне плана больше не нужны.
                # План — полный, а не остаток после повтора: иначе стёрлись бы рамки, написанные до сбоя.
                _lock_open(db, video)
                db.execute(_agent_rows(video, _own_versions(db, run.version_id))
                           .where(VideoAnnotation.frame_no.notin_(wanted or [-1])))
        except VideoClosed:
            log.warning("прогон %s: таску ролика %s сдают или сдали — дальше без него", run.id, video.id)
            stats["closed"] = stats.get("closed", 0) + 1
            stats["cursor"] = [pos + 1, -1]
            continue
        if mode == "scout":
            last = _last_frame(video)
            db.execute(VideoScout.__table__.delete().where(VideoScout.video_id == video.id))
            db.add(VideoScout(
                video_id=video.id, run_id=run.id, version_id=run.version_id,
                agent_name=graph.name if graph else None, step=step, gap_s=gap_s, last_frame=last,
                frames=seen,
                segments=agent_graph.segments(hits, step, round(gap_s * (video.fps or 25)), last),
            ))
        stats["videos"] += 1
        stats["cursor"] = [pos + 1, -1]
        run.stats = {**stats, "res": (run.stats or {}).get("res")}
        db.commit()


def _agent_rows(video, own):
    """Непроверенные рамки этого агента на ролике — то, что повторный прогон
    заменяет. `own` — его версии (`_own_versions`)."""
    return VideoAnnotation.__table__.delete().where(
        VideoAnnotation.video_id == video.id, VideoAnnotation.track_id.is_(None),
        VideoAnnotation.pending.is_(True), VideoAnnotation.agent_version_id.in_(own))


class VideoClosed(Exception):
    """Таску ролика сдали (или сдают) посреди прогона, либо ролик убрали — писать в него нельзя."""


def _lock_open(db, video):
    """Замок на ролик; VideoClosed, если таска не в работе, сдаётся или ролика нет.

    Сдача держит этот же замок до коммита. Ждать её до конца нельзя — это
    минуты, за них истечёт бронь карты; а дописать рамки мимо снятого плана —
    потерять их. Короткие правки строки (пометки, таги) укладываются в 5 с."""
    try:
        db.execute(text("SET LOCAL lock_timeout = '5s'"))
        row = db.execute(select(Task.status).join(TaskVideo, TaskVideo.task_id == Task.id)
                         .where(TaskVideo.id == video.id).with_for_update(of=TaskVideo)).first()
    except OperationalError as exc:
        db.rollback()
        if getattr(exc.orig, "pgcode", None) == "55P03":  # lock_not_available — идёт сдача
            raise VideoClosed() from exc
        raise
    if row is None or row[0] not in task_rights.WORK:
        db.rollback()
        raise VideoClosed()


def _write_video(db, run, video, frame_no, found, mapping):
    # Замена по кадру в одной транзакции: остановка на середине не теряет прежние рамки.
    _lock_open(db, video)
    db.execute(_agent_rows(video, _own_versions(db, run.version_id)).where(VideoAnnotation.frame_no == frame_no))
    rows = db.execute(select(VideoAnnotation).where(
        VideoAnnotation.video_id == video.id, VideoAnnotation.track_id.is_(None),
        VideoAnnotation.frame_no == frame_no)).scalars().all()
    found = _settle(db, VideoAnnotation, rows, found, mapping)
    put = 0
    for det in found:
        class_id = mapping.get(det["cls"])
        if not class_id:
            continue
        x, y, w, h = det["box"]
        wire = ({"kind": "polygon", "parts": det["parts"]} if det.get("parts")
                else {"kind": "bbox", "x": x, "y": y, "w": w, "h": h})
        parsed = shapes.from_wire(wire, video.width or 0, video.height or 0)
        if parsed is None:
            continue
        ann_type, geometry, _area = parsed
        attributes = {"conf": round(float(det["conf"]), 3)}
        if "sam" in det:
            attributes["sam"] = det["sam"]
        db.add(VideoAnnotation(
            video_id=video.id, track_id=None, frame_no=frame_no, class_id=_uuid(class_id),
            ann_type=ann_type, geometry=geometry, source="model", pending=True,
            attributes=attributes,
            agent_version_id=run.version_id, created_by=run.created_by,
        ))
        put += 1
    if put:
        # Кадр запоминается навсегда: отклонённые рамки удалят, а «проверено» на карточке должно их помнить.
        # Читаем под тем же замком строки ролика — список не теряет кадры соседнего вызова.
        seen = db.execute(select(TaskVideo.agent_frames).where(TaskVideo.id == video.id)).scalar() or []
        if frame_no not in seen:
            db.execute(update(TaskVideo).where(TaskVideo.id == video.id)
                       .values(agent_frames=sorted({*seen, frame_no})))
    db.commit()
    return put


def _load(weights):
    from ultralytics import YOLO

    return {nid: YOLO(os.path.join(config.DATA_DIR, row.file_path))
            for nid, row in weights.items()}


@contextmanager
def _beating(lease_id):
    """Бронь живёт 120 с без пульса, а первая закачка SAM2 large — 900 МБ.
    Пока грузятся модели, аренду продлевает своя нить со своей сессией."""
    stop = threading.Event()

    def pulse():
        while not stop.wait(20):
            db = SessionLocal()
            try:
                gpu.beat(db, lease_id)
            except Exception:
                log.exception("пульс загрузки моделей агента")
            finally:
                db.close()

    threading.Thread(target=pulse, name="agent-pulse", daemon=True).start()
    try:
        yield
    finally:
        stop.set()


def _load_sam(name, device):
    from sam2.build_sam import build_sam2
    from sam2.sam2_image_predictor import SAM2ImagePredictor

    _, cfg, _ = SAM_FILES[name]
    model = build_sam2(cfg, sam_weights(name), device=str(device))
    return SAM2ImagePredictor(model)


def sam_weights(name):
    """Путь к целым весам SAM2 на томе; нет — качаем с HuggingFace с проверкой длины."""
    from training_svc import embed

    file_name, _, repo = SAM_FILES[name]
    folder = config.auto_weights_dir("sam2")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, file_name)
    url = f"https://huggingface.co/facebook/sam2.1-hiera-{repo}/resolve/main/{file_name}"
    expected = embed._expected_size(url)
    if embed._looks_whole(path, expected, "hub"):
        return path
    if expected is None:
        raise RuntimeError(f"Весов {file_name} нет на томе, а HuggingFace не отвечает. "
                           f"Положите файл руками в {folder}.")
    got = embed._download(url, path + ".part", expected, "hub", lambda *_: supervise.touch())
    if got is None:
        raise RuntimeError(f"Не удалось скачать {file_name} с HuggingFace. "
                           f"Положите файл руками в {folder}.")
    os.replace(got, path)
    return path


def _allocated_mb(device):
    if device in (None, "cpu"):
        return 0
    try:
        import torch
        return int(torch.cuda.memory_allocated(device) / (1 << 20))
    except Exception:
        return 0


def _free():
    gc.collect()  # модели ultralytics сидят в циклах ссылок — без сборки кэш torch их блоки не отдаст
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass
    _trim()


@contextmanager
def _sam3_build():
    """SAM 3 собирается на процессоре: пик 7,3 ГБ памяти хоста (замер 11.10.2026), две разом — вдвое.
    По одной на контейнер — замком файла: прогоны и превью теперь разные процессы."""
    with open("/tmp/sam3-build.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # убитый процесс отпускает его сам
        yield


def _trim():
    """Отдать системе освобождённое. glibc держит его в арене нити: после выгрузки SAM 3 процесс
    оставался на 9 ГБ вместо 2, воркер рос до 13 ГБ и 11.10.2026 положил voran вместе с замером."""
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except OSError:
        pass


def _uuid(value):
    import uuid
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None
