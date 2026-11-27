"""Project data: importing a YOLO archive and serving what came out of it.

The wizard is resumable, so its state lives on the volume next to the project's
binaries (`_import.json`), not in the browser. Progress of the two long phases
goes through the usual job files, so the front end polls `/api/jobs/<id>` the
same way it does for everything else.
"""
import logging
import os
import tempfile
import threading
import time
import uuid
import zipfile

from flask import Blueprint, jsonify, request, send_file
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import aliased

from common import config, jobs, live, tags, task_frames
from common.auth import current_user, has_role, project_by_code, role_in
from common.db import SessionLocal
from common.models import (
    AgentRun,
    Annotation,
    ClassTag,
    DataprepJob,
    Dataset,
    Image,
    ImageTag,
    LabelClass,
    LabelClassTag,
    Project,
    Superclass,
    Tag,
    Task,
    TaskEvent,
    TaskVideo,
    TrainSet,
    VideoAnnotation,
    VideoTrack,
)
from common.storage import load_json, save_json, translit_slug
from common.web import InputError, color_field, json_body, public_error, str_field
from datasets_svc import importer, upload, video_busy
from datasets_svc.task_routes import _task_boxes
from common import shapes

bp = Blueprint("projects", __name__)

# Class colours the wizard offers when data.yaml brings none. Distinct at a
# glance on a photo, which rules out anything pale.
# Same scale as the UI palette (Radix step 9); neighbours alternate in hue.
PALETTE = [
    "#e5484d", "#0090ff", "#f76b15", "#29a383", "#6e56cf", "#00a2c7",
    "#d6409f", "#3e63dd", "#ffc53d", "#46a758", "#8e4ec6", "#7ce2fe",
]
# Images written between commits: a batch keeps memory flat on a 100k dataset
# without making progress look frozen.
WRITE_BATCH = 200
log = logging.getLogger(__name__)


def _manifest_file(project_id):
    return os.path.join(config.project_dir(project_id), "_manifest.json")


def _state(project_id):
    return load_json(config.project_import_file(project_id), None)


def _save_state(project_id, state):
    os.makedirs(config.project_dir(project_id), exist_ok=True)
    save_json(config.project_import_file(project_id), state)


# Замок на импорт проекта: отмена, запись и поток разбора меняют одно состояние.
_import_locks: dict = {}
_import_locks_guard = threading.Lock()


def _import_lock(project_id):
    with _import_locks_guard:
        return _import_locks.setdefault(str(project_id), threading.Lock())


def _save_if_current(project_id, job_id, state) -> bool:
    """Записать состояние, только если импорт всё ещё этой работы.

    Номер работы — токен: после «Отменить» или нового архива поток прежней
    работы больше ничего не пишет (раньше он возвращал отменённый архив)."""
    with _import_lock(project_id):
        current = _state(project_id) or {}
        if current.get("job_id") != job_id:
            return False
        _save_state(project_id, {**state, "job_id": job_id})
        return True


def _get_by_uuid(db, model, raw):
    """db.get() raises on a malformed uuid in the URL; a 404 is the honest answer."""
    try:
        return db.get(model, uuid.UUID(str(raw)))
    except (ValueError, AttributeError):
        return None


def _free_identifier(db, project_id, base):
    """A Cyrillic name slugifies to nothing, so several imports into one project
    would collide on (project_id, identifier). Suffix until it is free."""
    base = base or "dataset"
    taken = set(db.execute(
        select(Dataset.identifier).where(Dataset.project_id == project_id)
    ).scalars())
    if base not in taken:
        return base
    n = 2
    while f"{base}_{n}" in taken:
        n += 1
    return f"{base}_{n}"


def _resolve(code, needed="viewer"):
    """(db, project, error_response). Caller closes db when it is not None."""
    db = SessionLocal()
    user = current_user(db)
    if user is None:
        db.close()
        return None, None, (jsonify({"error": "Не выполнен вход."}), 401)
    project = project_by_code(db, code)
    if project is None:
        db.close()
        return None, None, (jsonify({"error": "Проект не найден."}), 404)
    if not has_role(role_in(db, user, project), needed):
        db.close()
        return None, None, (jsonify({"error": "Недостаточно прав в проекте."}), 403)
    return db, project, None


def _role(db, project):
    """Роль текущего пользователя — интерфейсу, чтобы не предлагать лишнего."""
    return role_in(db, current_user(db), project)


# --------------------------------------------------------------------------- #
# Import: upload and scan
# --------------------------------------------------------------------------- #
def _run_scan_job(job_id, project_id, zip_path, archive_info):
    try:
        jobs.update(job_id, message="Читаю разметку", phase="scan")

        def progress(done, total):
            jobs.update(job_id, processed=done, total=total)

        report, manifest = importer.scan(zip_path, progress=progress)
        save_json(_manifest_file(project_id), manifest)
        if not _save_if_current(project_id, job_id, {
            "status": "classes",
            "archive": archive_info,
            "zip_path": zip_path,
            "report": report,
        }):
            # Отменили, пока читали: свой архив убираем сами.
            for path in (zip_path, _manifest_file(project_id)):
                try:
                    os.remove(path)
                except OSError:
                    pass
            jobs.update(job_id, status="error", error="Импорт отменён.")
            return
        jobs.update(job_id, status="done", result={"images": report["images"]})
    except importer.ImportError_ as exc:
        _fail(project_id, job_id, str(exc), zip_path)
    except zipfile.BadZipFile:
        _fail(project_id, job_id, "Файл не является zip-архивом", zip_path)
    except Exception as exc:  # noqa: BLE001
        _fail(project_id, job_id, public_error(exc, "Архив не разобрался."), zip_path)


def _fail(project_id, job_id, message, zip_path=None):
    """Импорт не удался: архив прочь, ошибка в мастер, проект снова «готов».

    Раньше проект навсегда оставался «Импорт выполняется»: экспорт выключен,
    набор не создать, повторный импорт — 409."""
    if zip_path:
        try:
            os.remove(zip_path)
        except OSError:
            pass
    _save_if_current(project_id, job_id, {"status": "error", "error": message})
    jobs.update(job_id, status="error", error=message)
    _back_to_ready(project_id)


def _back_to_ready(project_id):
    with SessionLocal() as db:
        project = db.get(Project, project_id)
        if project is not None and project.status == "importing":
            project.status = "ready"
            db.commit()


def recover_imports():
    """При старте сервиса: работы разбора и записи жили в потоках прежнего
    процесса и умерли вместе с ним. Говорим об этом и отпускаем проект."""
    with SessionLocal() as db:
        stuck = db.execute(select(Project.id).where(Project.status == "importing")).scalars().all()
    referenced = set()
    for pid in stuck:
        state = _state(pid) or {}
        if state.get("status") in ("scanning", "writing"):
            _save_state(pid, {**state, "status": "error",
                              "error": "Импорт прервался перезапуском сервиса — начните заново."})
            _back_to_ready(pid)
            for path in (state.get("zip_path"), _manifest_file(pid)):
                try:
                    os.remove(path)
                except (OSError, TypeError):
                    pass
        elif state.get("zip_path"):
            referenced.add(os.path.abspath(state["zip_path"]))
        # Ошибка прошлых версий проект не отпускала; без состояния — держать нечего.
        if not state or state.get("status") == "error":
            _back_to_ready(pid)
    _sweep_tmp(referenced)


def _sweep_tmp(referenced, max_age=3600):
    """Архивы в _tmp, на которые не ссылается ни один импорт, — сироты отмен."""
    try:
        names = os.listdir(config.TMP_DIR)
    except OSError:
        return
    now = time.time()
    for name in names:
        path = os.path.abspath(os.path.join(config.TMP_DIR, name))
        if not name.endswith(".zip") or path in referenced:
            continue
        try:
            if now - os.path.getmtime(path) > max_age:
                os.remove(path)
        except OSError:
            pass


@bp.post("/api/projects/<code>/import")
def start_import(code):
    db, project, err = _resolve(code, "admin")
    if err:
        return err
    try:
        if "file" not in request.files:
            return jsonify({"error": "Файл не передан."}), 400
        file = request.files["file"]
        if not file.filename or not file.filename.lower().endswith(".zip"):
            return jsonify({"error": "Нужен .zip архив."}), 400

        blocked = _import_blocked(db, project)
        if blocked:
            return blocked
        full = upload.room_error(request.content_length or 0)
        if full:
            return jsonify({"error": full, "code": "no_space"}), 507

        os.makedirs(config.TMP_DIR, exist_ok=True)
        fd, zip_path = tempfile.mkstemp(suffix=".zip", dir=config.TMP_DIR)
        os.close(fd)
        started = time.time()
        file.save(zip_path)
        archive_info = {
            "name": file.filename,
            "size_bytes": os.path.getsize(zip_path),
            "upload_seconds": round(time.time() - started, 1),
        }
        job_id = _begin_scan(db, project, zip_path, archive_info)
        return jsonify({"job_id": job_id}), 202
    finally:
        db.close()


def _import_blocked(db, project):
    """Почему в проект нельзя грузить архив, или ``None``."""
    existing = _state(project.id)
    if existing and existing.get("status") in ("scanning", "writing"):
        return jsonify({"error": "Импорт уже идёт."}), 409
    return None


def _begin_scan(db, project, zip_path, archive_info, upload_id=None):
    """Архив на месте — запустить разбор. Возвращает номер работы.

    Номер загрузки пишется сюда же, одной записью: разбор маленького архива
    кончается за миллисекунды, и вторая запись состояния следом успевала бы
    затереть его «classes» обратно на «scanning».
    """
    project.status = "importing"
    db.commit()
    job_id = jobs.create("import-scan", message="Подготовка", project_id=project.id)
    with _import_lock(project.id):
        _save_state(project.id, {
            "status": "scanning",
            "archive": archive_info,
            "zip_path": zip_path,
            "job_id": job_id,
            # Ради повторного «finish» после потерянного ответа.
            **({"upload": {"id": upload_id}} if upload_id else {}),
        })
    threading.Thread(
        target=_run_scan_job,
        args=(job_id, project.id, zip_path, archive_info),
        daemon=True,
    ).start()
    return job_id


# --------------------------------------------------------------------------- #
# Import: кусочная загрузка архива (см. upload.py, почему не одним запросом)
# --------------------------------------------------------------------------- #
@bp.post("/api/projects/<code>/import/upload")
def begin_upload(code):
    db, project, err = _resolve(code, "admin")
    if err:
        return err
    try:
        blocked = _import_blocked(db, project)
        if blocked:
            return blocked
        data = json_body()
        name = str(data.get("name") or "")
        try:
            size = int(data.get("size"))
        except (TypeError, ValueError):
            size = 0
        if not name.lower().endswith(".zip") or size <= 0:
            return jsonify({"error": "Нужен .zip архив."}), 400
        full = upload.room_error(size)
        if full:
            return jsonify({"error": full, "code": "no_space"}), 507
        up = upload.begin(_state(project.id), name, size)
        _save_state(project.id, {
            "status": "uploading",
            "upload": up,
            "started": time.time(),
        })
        return jsonify({
            "upload_id": up["id"],
            "chunk_bytes": upload.CHUNK_BYTES,
            "received": up["received"],
            "size": up["size"],
        })
    finally:
        db.close()


@bp.put("/api/projects/<code>/import/upload/<upload_id>")
def put_chunk(code, upload_id):
    db, project, err = _resolve(code, "admin")
    if err:
        return err
    try:
        state = _state(project.id) or {}
        up = state.get("upload")
        if state.get("status") != "uploading" or not up or up["id"] != upload_id:
            return jsonify({"error": "Эта загрузка уже не идёт."}), 410
        try:
            offset = int(request.args.get("offset", "0"))
        except ValueError:
            return jsonify({"error": "Позиция куска не число."}), 400
        try:
            received = upload.receive(up, offset, request.stream)
        except upload.UploadError as exc:
            return jsonify({"error": str(exc), "received": exc.received}), exc.status
        up["received"] = received
        _save_state(project.id, state)
        return jsonify({"received": received})
    finally:
        db.close()


@bp.post("/api/projects/<code>/import/upload/<upload_id>/finish")
def finish_upload(code, upload_id):
    db, project, err = _resolve(code, "admin")
    if err:
        return err
    try:
        state = _state(project.id) or {}
        # Повтор после потерянного ответа: разбор уже идёт — отвечаем тем же.
        if (
            state.get("status") == "scanning"
            and (state.get("upload") or {}).get("id") == upload_id
        ):
            return jsonify({"job_id": state.get("job_id")}), 202
        up = state.get("upload")
        if state.get("status") != "uploading" or not up or up["id"] != upload_id:
            return jsonify({"error": "Эта загрузка уже не идёт."}), 410
        try:
            zip_path = upload.finish(up)
        except upload.UploadError as exc:
            return jsonify({"error": str(exc), "received": exc.received}), exc.status
        archive_info = {
            "name": up["name"],
            "size_bytes": up["size"],
            "upload_seconds": round(time.time() - float(state.get("started") or time.time()), 1),
        }
        job_id = _begin_scan(db, project, zip_path, archive_info, up["id"])
        return jsonify({"job_id": job_id}), 202
    finally:
        db.close()


@bp.get("/api/projects/<code>/import")
def get_import(code):
    db, project, err = _resolve(code)
    if err:
        return err
    try:
        state = _state(project.id) or {"status": "none"}
        # zip_path is a server detail; the wizard never needs it.
        out = {k: v for k, v in state.items() if k not in ("zip_path", "started")}
        return jsonify(out)
    finally:
        db.close()


@bp.delete("/api/projects/<code>/import")
def cancel_import(code):
    db, project, err = _resolve(code, "admin")
    if err:
        return err
    try:
        with _import_lock(project.id):
            state = _state(project.id) or {}
            if state.get("status") == "writing":
                return jsonify({"error": "Запись уже идёт — дождитесь её конца."}), 409
            zip_path = state.get("zip_path")
            if zip_path:
                try:
                    os.remove(zip_path)
                except OSError:
                    pass
            upload.discard(state.get("upload"))
            for path in (_manifest_file(project.id), config.project_import_file(project.id)):
                try:
                    os.remove(path)
                except OSError:
                    pass
        project.status = "ready"
        db.commit()
        return jsonify({"ok": True})
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Import: writing to the database
# --------------------------------------------------------------------------- #
def _run_write_job(job_id, project_id, plan, zip_path, manifest, user_id):
    db = SessionLocal()
    before = _state(project_id) or {}
    made = {"dataset": None, "classes": [], "superclasses": []}
    written = 0
    try:
        jobs.update(job_id, message="Записываю изображения", phase="write",
                    total=len(manifest))
        images_dir = config.project_images_dir(project_id)
        thumbs_dir = config.project_thumbs_dir(project_id)
        os.makedirs(images_dir, exist_ok=True)
        os.makedirs(thumbs_dir, exist_ok=True)

        dataset = Dataset(
            project_id=project_id,
            name=plan["dataset_name"],
            identifier=_free_identifier(db, project_id, plan["dataset_identifier"]),
            created_by=user_id,
        )
        db.add(dataset)
        db.flush()
        made["dataset"] = dataset.id

        superclass_ids = {
            sc.name: sc.id for sc in db.execute(
                select(Superclass).where(Superclass.project_id == project_id)
            ).scalars()
        }
        for sc in plan["superclasses"]:
            row = Superclass(
                project_id=project_id, name=sc["name"], color=sc["color"],
                created_by=user_id,
            )
            db.add(row)
            db.flush()
            superclass_ids[sc["name"]] = row.id
            made["superclasses"].append(row.id)

        project = db.get(Project, project_id)
        had_classes = db.execute(
            select(func.count()).select_from(LabelClass).where(LabelClass.project_id == project_id)
        ).scalar_one() > 0
        next_index = project.next_class_index or 0
        class_ids = {}
        for cls in plan["classes"]:
            if cls.get("target"):
                class_ids[cls["class_index"]] = uuid.UUID(cls["target"])
                continue
            # В проекте с классами номер из архива столкнулся бы с занятым
            if had_classes:
                index, next_index = next_index, next_index + 1
            else:
                index = cls["class_index"]
            row = LabelClass(
                project_id=project_id,
                superclass_id=superclass_ids.get(cls.get("superclass")),
                class_index=index,
                name=cls["name"],
                color=cls["color"],
                created_by=user_id,
            )
            db.add(row)
            db.flush()
            class_ids[cls["class_index"]] = row.id
            made["classes"].append(row.id)
        # Номера пришли из архива или от счётчика: двигаем отметку за ними, иначе
        # следующий класс, созданный руками, налетит на занятый. Только вверх.
        new = [c for c in plan["classes"] if not c.get("target")]
        if new:
            top = next_index if had_classes else max(c["class_index"] for c in new) + 1
            project.next_class_index = max(project.next_class_index or 0, top)
        db.commit()

        unreadable = orphan_boxes = 0
        with zipfile.ZipFile(zip_path) as zf:
            for i, entry in enumerate(manifest):
                # Свой SAVEPOINT на кадр: один негодный кадр — это «не открылся»,
                # а не упавший импорт с половиной записанного.
                savepoint = db.begin_nested()
                try:
                    put = _write_one(db, zf, entry, project_id, dataset.id, class_ids,
                                     images_dir, thumbs_dir, user_id)
                except Exception:  # noqa: BLE001
                    savepoint.rollback()
                    log.exception("импорт: кадр %s не записан", entry.get("image"))
                    unreadable += 1
                    put = None
                else:
                    savepoint.commit()
                if put is None:
                    pass
                elif put == "unreadable":
                    unreadable += 1
                else:
                    written += 1
                    orphan_boxes += put

                if (i + 1) % WRITE_BATCH == 0:
                    db.commit()
                    jobs.update(job_id, processed=i + 1)
        db.commit()

        project = db.get(Project, project_id)
        project.status = "ready"
        db.commit()

        result = {
            "dataset_id": str(dataset.id),
            "images": written,
            "unreadable": unreadable,
            "orphan_boxes": orphan_boxes,
        }
        # Прошлые шаги остаются: после записи мастер показывает архив и отчёт,
        # а не зовёт выбрать архив заново.
        _save_if_current(project_id, job_id, {
            "status": "done", "result": result, "archive": before.get("archive"),
            "report": before.get("report"), "dataset_name": plan["dataset_name"],
        })
        jobs.update(job_id, processed=len(manifest), status="done", result=result)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        if not written:
            _undo_empty(made)
        _fail(project_id, job_id, public_error(exc, "Запись импорта прервалась."))
    finally:
        db.close()
        for path in (zip_path, _manifest_file(project_id)):
            try:
                os.remove(path)
            except OSError:
                pass


def _undo_empty(made):
    """Не записалось ни кадра — убрать созданные датасет и классы: иначе
    повторный импорт упирался в «В проекте уже есть классы»."""
    with SessionLocal() as db:
        if made["dataset"]:
            db.execute(Dataset.__table__.delete().where(Dataset.id == made["dataset"]))
        if made["classes"]:
            db.execute(LabelClass.__table__.delete().where(LabelClass.id.in_(made["classes"])))
        if made["superclasses"]:
            db.execute(Superclass.__table__.delete().where(Superclass.id.in_(made["superclasses"])))
        db.commit()


def _write_one(db, zf, entry, project_id, dataset_id, class_ids, images_dir, thumbs_dir, user_id):
    """Один кадр архива → строки. "unreadable" — пиксели битые; иначе число
    рамок, оставшихся без класса."""
    image = Image(
        project_id=project_id,
        dataset_id=dataset_id,
        file_name=os.path.basename(entry["image"]),
        file_path="",
        split=entry["split"],
        created_by=user_id,
    )
    db.add(image)
    db.flush()

    dest = os.path.join(images_dir, f"{image.id}.jpg")
    thumb = os.path.join(thumbs_dir, f"{image.id}.jpg")
    info = importer.extract_image(zf, entry["image"], dest, thumb)
    if info is None:
        # Damage inside the pixel data — the header parsed during
        # the scan, so it is only visible now. Drop the image whole.
        db.delete(image)
        return "unreadable"

    width, height, size_bytes = info
    image.file_path = os.path.relpath(dest, config.DATA_DIR)
    image.width = width
    image.height = height
    image.size_bytes = size_bytes

    # `boxes` — манифест, записанный прежней версией: он лежит
    # файлом между разбором архива и записью, и импорт, начатый до
    # обновления, дописывается уже после него.
    orphans = 0
    for shape in entry.get("shapes", entry.get("boxes") or []):
        class_id = class_ids.get(importer.class_of(shape))
        if class_id is None:
            orphans += 1
            continue
        parsed = importer.to_pixels(shape, width, height)
        if parsed is None:
            # Контур, от которого после пересчёта в пиксели ничего
            # не осталось. Кадр из-за одного объекта не роняем.
            orphans += 1
            continue
        ann_type, geometry, area = parsed
        db.add(Annotation(
            image_id=image.id,
            class_id=class_id,
            ann_type=ann_type,
            geometry=geometry,
            area=round(area, 2),
            created_by=user_id,
        ))
    db.flush()
    return orphans


@bp.post("/api/projects/<code>/import/commit")
def commit_import(code):
    db, project, err = _resolve(code, "admin")
    if err:
        return err
    try:
        data = json_body()
        with _import_lock(project.id):
            state = _state(project.id)
            if not state or state.get("status") != "classes":
                return jsonify({"error": "Импорт не готов к записи."}), 409
            manifest = load_json(_manifest_file(project.id), None)
            if manifest is None:
                return jsonify({"error": "Список файлов потерян, начните импорт заново."}), 409
            plan, error = _build_plan(db, project, data, state)
            if error:
                return jsonify({"error": error}), 400

            user = current_user(db)
            job_id = jobs.create("import-write", message="Подготовка",
                                 total=len(manifest), project_id=project.id,
                                 owner=user.id if user else None)
            state["status"] = "writing"
            state["job_id"] = job_id
            _save_state(project.id, state)
        threading.Thread(
            target=_run_write_job,
            args=(job_id, project.id, plan, state["zip_path"], manifest, user.id),
            daemon=True,
        ).start()
        return jsonify({"job_id": job_id}), 202
    finally:
        db.close()


def _build_plan(db, project, data, state):
    """Проверить, что вернул шаг классов. Класс архива либо сопоставлен с
    классом проекта (``target``), либо заводится новым — тогда нужно имя, и
    оно не должно совпасть с уже существующим (имена уникальны без регистра)."""
    existing = {
        str(c.id): c for c in db.execute(
            select(LabelClass).where(LabelClass.project_id == project.id)
        ).scalars()
    }
    taken_names = {c.name.casefold() for c in existing.values()}
    existing_sc = {
        sc.name.casefold(): sc.name for sc in db.execute(
            select(Superclass).where(Superclass.project_id == project.id)
        ).scalars()
    }
    dataset_name = str_field(data, "dataset_name", max_len=DATASET_NAME_MAX,
                             label="Название датасета")
    if not dataset_name:
        return None, "Укажите название датасета."
    for key in ("superclasses", "classes"):
        rows = data.get(key) or []
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise InputError(f"{key}: ожидается список объектов.", key)

    known = {c["class_index"] for c in state["report"]["classes"]}
    superclasses = []
    seen_sc = set()
    for i, sc in enumerate(data.get("superclasses") or []):
        name = str_field(sc, "name", max_len=4096, label="Суперкласс")
        if not name or name in seen_sc or name.casefold() in existing_sc:
            continue
        if len(name) > NAME_MAX:
            return None, f"Название суперкласса длиннее {NAME_MAX} символов."
        seen_sc.add(name)
        superclasses.append({
            "name": name,
            "color": color_field(sc, "color", label="Цвет суперкласса")
            or PALETTE[i % len(PALETTE)],
        })

    classes = []
    seen_idx = set()
    for i, cls in enumerate(data.get("classes") or []):
        try:
            class_index = int(cls["class_index"])
        except (KeyError, TypeError, ValueError):
            return None, "Класс без идентификатора."
        if not 0 <= class_index < 2 ** 31:
            return None, f"Номер класса {class_index} вне допустимого."
        if class_index not in known:
            return None, f"Класс {class_index} не встречался в архиве."
        if class_index in seen_idx:
            return None, f"Класс {class_index} указан дважды."
        seen_idx.add(class_index)
        target = cls.get("target")
        if target:
            if str(target) not in existing:
                return None, f"Класс {class_index} сопоставлен с классом, которого нет в проекте."
            classes.append({"class_index": class_index, "target": str(target)})
            continue
        name = str_field(cls, "name", max_len=4096, label=f"Класс {class_index}")
        if not name:
            return None, f"Класс {class_index} без названия."
        if len(name) > NAME_MAX:
            return None, f"Название класса {class_index} длиннее {NAME_MAX} символов."
        if name.casefold() in taken_names:
            return None, (f"Класс «{name}» уже есть в проекте — выберите его в сопоставлении "
                          "или назовите новый иначе.")
        taken_names.add(name.casefold())
        superclass = str_field(cls, "superclass", max_len=4096,
                               label=f"Суперкласс класса {class_index}") or None
        if superclass and superclass.casefold() in existing_sc:
            superclass = existing_sc[superclass.casefold()]
        elif superclass and superclass not in seen_sc:
            return None, f"Суперкласс «{superclass}» не объявлен."
        classes.append({
            "class_index": class_index,
            "name": name,
            "color": color_field(cls, "color", label=f"Цвет класса {class_index}")
            or PALETTE[i % len(PALETTE)],
            "superclass": superclass,
        })
    if not classes:
        return None, "Не заполнен ни один класс."

    return {
        "dataset_name": dataset_name,
        "dataset_identifier": translit_slug(dataset_name) or "dataset",
        "superclasses": superclasses,
        "classes": classes,
    }, None


# --------------------------------------------------------------------------- #
# Reading project data
# --------------------------------------------------------------------------- #
@bp.get("/api/projects/<code>/datasets")
def list_datasets(code):
    db, project, err = _resolve(code)
    if err:
        return err
    try:
        rows = db.execute(
            select(
                Dataset,
                func.count(Image.id),
            )
            .outerjoin(Image, Image.dataset_id == Dataset.id)
            .where(Dataset.project_id == project.id)
            .group_by(Dataset.id)
            .order_by(Dataset.created_at)
        ).all()
        return jsonify({"datasets": [
            {
                "id": str(ds.id),
                "name": ds.name,
                "identifier": ds.identifier,
                "images_count": count,
                "created_at": ds.created_at.isoformat(),
            }
            for ds, count in rows
        ]})
    finally:
        db.close()


def _wanted_classes(project_id, db, raw):
    """Номера классов из запроса → их id в проекте.

    Список, а не одно значение: «покажи кадры, где есть вагон или столб» —
    обычный вопрос, а до 08.09.2026 фильтр брал ровно один класс, и такой
    вопрос приходилось задавать в два захода и складывать глазами.
    """
    numbers = []
    for piece in (raw or "").split(","):
        piece = piece.strip()
        if not piece:
            continue
        try:
            numbers.append(int(piece))
        except ValueError:
            raise InputError(f"classes: «{piece}» — не номер класса.", "classes")
    if not numbers:
        return []
    found = dict(db.execute(
        select(LabelClass.class_index, LabelClass.id).where(
            LabelClass.project_id == project_id,
            LabelClass.class_index.in_(numbers),
        )
    ).all())
    # Молча снять фильтр значило бы показать все кадры под видом отобранных.
    missing = sorted(set(numbers) - set(found))
    if missing:
        raise InputError(f"Классов с номерами {missing} в проекте нет.", "classes")
    return list(found.values())


SPLITS = ("train", "val", "test", "other")


def _split_arg():
    split = request.args.get("split") or None
    if split is not None and split not in SPLITS:
        raise InputError(f"split: одно из {', '.join(SPLITS)}.", "split")
    return split


def _image_query(db, project, *, dataset_ids, split, class_ids, only_empty,
                 name_like=None, tags_in=(), tags_ex=(), image_id=None, pending=False):
    """Запрос кадров проекта под общий набор фильтров.

    Только кадры датасетов — данные проекта. Кадр таски без `dataset_id` —
    черновик: ещё не принят, а то и забракован («deleted» снимает датасет, а
    файл живёт до закрытия таски). 01.10.2026 в РСМ-2000 из 62 таких кадров 61
    были забракованными. Показывать их в «Все кадры» значило смешать данные с
    мусором, а паспорт проекта, выгрузка и наборы считают только датасеты —
    сетка расходилась с паспортом на те же 62 (151 против 213). Отвергнут и
    чип «вне датасетов»: он вывел бы забракованное туда, где ищут данные, а
    черновики и так видны в своей таске.
    """
    q = select(Image).where(Image.project_id == project.id)
    if dataset_ids:
        q = q.where(Image.dataset_id.in_(dataset_ids))
    else:
        q = q.where(Image.dataset_id.isnot(None))
    if split:
        q = q.where(Image.split == split)
    if only_empty:
        q = q.where(~Image.id.in_(select(Annotation.image_id)))
    if class_ids:
        # Кадр подходит, если на нём есть хоть один из выбранных классов.
        q = q.where(
            Image.id.in_(
                select(Annotation.image_id)
                .where(Annotation.class_id.in_(class_ids))
            )
        )
    if name_like:
        q = q.where(Image.file_name.ilike(f"%{_like_escape(name_like)}%", escape="\\"))
    # «Нужен» — каждый из тагов, «исключить» — ни одного
    for tag_id in tags_in:
        q = q.where(Image.id.in_(select(ImageTag.image_id).where(ImageTag.tag_id == tag_id)))
    if tags_ex:
        q = q.where(~Image.id.in_(select(ImageTag.image_id).where(ImageTag.tag_id.in_(tags_ex))))
    if image_id is not None:
        q = q.where(Image.id == image_id)
    if pending:
        # «На проверке»: агент, позванный в датасете, оставил непроверенное
        q = q.where(task_frames.has_pending())
    return q


def _like_escape(s):
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _wanted_tags(project_id, db, raw, field):
    """id тагов из запроса; чужой или неизвестный — ошибка, а не молча снятый фильтр."""
    ids = []
    for piece in (raw or "").split(","):
        piece = piece.strip()
        if not piece:
            continue
        tag = _get_by_uuid(db, Tag, piece)
        if tag is None or tag.project_id != project_id:
            raise InputError(f"{field}: тага «{piece}» в проекте нет.", field)
        ids.append(tag.id)
    return ids


def _ordered(q, order):
    if order == "objects":
        # Кадры с аномальным числом объектов — первые кандидаты на проверку.
        counts = (
            select(Annotation.image_id.label("iid"), func.count().label("n"))
            .group_by(Annotation.image_id)
            .subquery()
        )
        return (
            q.outerjoin(counts, counts.c.iid == Image.id)
            .order_by(func.coalesce(counts.c.n, 0).desc(), Image.file_name)
        )
    return q.order_by(Image.file_name, Image.id)


def _shapes_by_image(db, ids):
    """Геометрия пачкой: отдельный запрос на кадр — это шестьдесят поездок."""
    by_image = {i: [] for i in ids}
    if not ids:
        return by_image
    for ann, idx, name, color in db.execute(
        select(Annotation, LabelClass.class_index, LabelClass.name, LabelClass.color)
        .join(LabelClass, LabelClass.id == Annotation.class_id)
        .where(Annotation.image_id.in_(ids))
    ).all():
        wire = shapes.to_wire(ann.ann_type, ann.geometry)
        if not wire:
            continue
        # Номер рамки едет к клиенту и обратно: по нему сохранение узнаёт
        # нетронутую рамку агента и не стирает её автора.
        by_image[ann.image_id].append({
            "id": str(ann.id), **wire, "class_index": idx, "name": name,
            "color": color,
        })
    return by_image


def _tags_by_image(db, ids):
    """Имена тагов пачкой — для подписи кадра в просмотре."""
    by_image = {i: [] for i in ids}
    if not ids:
        return by_image
    for image_id, name in db.execute(
        select(ImageTag.image_id, Tag.name).join(Tag, Tag.id == ImageTag.tag_id)
        .where(ImageTag.image_id.in_(ids)).order_by(Tag.name)
    ).all():
        by_image[image_id].append(name)
    return by_image


def _image_row(img, boxes, dataset=None, tags=None):
    row = {
        "id": str(img.id),
        "file_name": img.file_name,
        "split": img.split,
        "task_status": img.task_status,
        "width": img.width,
        "height": img.height,
        "size_bytes": img.size_bytes,
        "annotations": len(boxes),
        "rev": img.annotations_rev,
        "boxes": boxes,
    }
    if dataset is not None:
        row["dataset_id"] = str(dataset.id)
        row["dataset_name"] = dataset.name
    if tags is not None:
        row["tags"] = tags
    return row


@bp.get("/api/projects/<code>/images")
def project_images(code):
    """Кадры всего проекта разом, с пометкой, из какого они датасета.

    Отдельная ручка, а не «датасет со звёздочкой»: у проекта нет ни одного
    паспорта датасета, зато есть свой — какие датасеты вообще выбирать. Ходить
    за кадрами по одному датасету, когда смотрят все, значило бы склеивать
    страницы на клиенте и врать в счётчике.
    """
    db, project, err = _resolve(code)
    if err:
        return err
    try:
        picked = [
            d for d in db.execute(
                select(Dataset).where(Dataset.project_id == project.id)
                .order_by(Dataset.created_at)
            ).scalars()
        ]
        by_id = {d.id: d for d in picked}
        raw = (request.args.get("datasets") or "").strip()
        chosen = []
        for piece in raw.split(","):
            row = _get_by_uuid(db, Dataset, piece.strip()) if piece.strip() else None
            if row is not None and row.project_id == project.id:
                chosen.append(row.id)

        split = _split_arg()
        only_empty = request.args.get("empty") == "1"
        order = request.args.get("sort", "name")
        class_ids = _wanted_classes(project.id, db, request.args.get("classes"))
        tags_in = _wanted_tags(project.id, db, request.args.get("tags"), "tags")
        tags_ex = _wanted_tags(project.id, db, request.args.get("notags"), "notags")
        name_like = (request.args.get("q") or "").strip()[:255] or None
        # Один кадр по адресу: ссылка на кадр открывает его просмотр
        image_id = None
        if request.args.get("image"):
            one = _get_by_uuid(db, Image, request.args["image"])
            if one is None or one.project_id != project.id:
                return jsonify({"error": "Кадр не найден."}), 404
            image_id = one.id
        try:
            limit = min(max(int(request.args.get("limit", 60)), 0), 200)
            offset = max(int(request.args.get("offset", 0)), 0)
        except ValueError:
            limit, offset = 60, 0

        q = _image_query(
            db, project, dataset_ids=chosen, split=split,
            class_ids=class_ids, only_empty=only_empty,
            name_like=name_like, tags_in=tags_in, tags_ex=tags_ex, image_id=image_id,
            pending=request.args.get("pending") == "1",
        )
        # Выбор группы или всего отбора: только id, без кадров — их может быть десятки тысяч
        if request.args.get("ids_only") == "1":
            # free=1 — без кадров с живой копией: их всё равно не взять (флажок группы)
            if request.args.get("free") == "1":
                q = q.where(~task_frames.live_copy())
            ids = db.execute(_ordered(q.with_only_columns(Image.id), order)).scalars().all()
            return jsonify({"ids": [str(i) for i in ids], "matched": len(ids)})
        matched = db.execute(
            select(func.count()).select_from(q.subquery())
        ).scalar_one()
        images = db.execute(_ordered(q, order).limit(limit).offset(offset)).scalars().all() if limit else []
        page_ids = [i.id for i in images]
        # Рамки в виде редактора: «Фокус» датасета подписывает их и знает непроверенное агента
        by_image = _task_boxes(db, page_ids)
        tags_of = _tags_by_image(db, page_ids)
        tag_ids = tags.of(db, "image", page_ids)
        held = task_frames.live_copies(db, page_ids)
        origin = {t.id: t for t in db.execute(
            select(Task).where(Task.id.in_({i.task_id for i in images if i.task_id}))).scalars()}

        # Сводка отбора для галереи: сколько кадров в каждой группе и чем они размечены
        summary = None
        if request.args.get("summary") == "1":
            sub = q.subquery()
            summary = {
                "by_dataset": {
                    str(k): n for k, n in db.execute(
                        select(sub.c.dataset_id, func.count()).group_by(sub.c.dataset_id)
                    ).all()
                },
                "by_split": dict(db.execute(
                    select(sub.c.split, func.count()).group_by(sub.c.split)
                ).all()),
                "boxes_by_class": {
                    str(idx): n for idx, n in db.execute(
                        select(LabelClass.class_index, func.count())
                        .select_from(Annotation)
                        .join(LabelClass, LabelClass.id == Annotation.class_id)
                        .where(Annotation.image_id.in_(select(sub.c.id)))
                        .group_by(LabelClass.class_index)
                    ).all()
                },
            }

        # Итоги — по тому же множеству, что и сетка (см. `_image_query`).
        splits = dict(db.execute(
            select(Image.split, func.count(Image.id))
            .where(Image.project_id == project.id, Image.dataset_id.isnot(None))
            .group_by(Image.split)
        ).all())
        per_dataset = dict(db.execute(
            select(Image.dataset_id, func.count(Image.id))
            .where(Image.project_id == project.id, Image.dataset_id.isnot(None))
            .group_by(Image.dataset_id)
        ).all())
        return jsonify({
            "datasets": [
                {"id": str(d.id), "name": d.name, "identifier": d.identifier,
                 "images": per_dataset.get(d.id, 0)}
                for d in picked
            ],
            "splits": splits,
            "total": sum(splits.values()),
            "matched": matched,
            "summary": summary,
            "my_role": _role(db, project),
            "images": [
                {
                    **_image_row(img, by_image[img.id], by_id.get(img.dataset_id), tags_of[img.id]),
                    "tag_ids": [str(t) for t in tag_ids.get(img.id, [])],
                    "held": {"task_id": str(held[img.id][0]), "name": held[img.id][1]} if img.id in held else None,
                    "origin_task": {"id": str(img.task_id), "name": origin[img.task_id].name,
                                    "status": origin[img.task_id].status} if img.task_id in origin else None,
                }
                for img in images
            ],
        })
    finally:
        db.close()


@bp.get("/api/projects/<code>/datasets/<dataset_id>")
def dataset_detail(code, dataset_id):
    db, project, err = _resolve(code)
    if err:
        return err
    try:
        dataset = _get_by_uuid(db, Dataset, dataset_id)
        if dataset is None or dataset.project_id != project.id:
            return jsonify({"error": "Датасет не найден."}), 404

        splits = dict(db.execute(
            select(Image.split, func.count(Image.id))
            .where(Image.dataset_id == dataset.id)
            .group_by(Image.split)
        ).all())
        images_total = sum(splits.values())
        annotations = db.execute(
            select(func.count(Annotation.id))
            .join(Image, Annotation.image_id == Image.id)
            .where(Image.dataset_id == dataset.id)
        ).scalar_one()
        # Здоровье датасета: сколько кадров вообще без объектов и один ли у
        # него размер. Разнобой разрешений ломает обучение, и увидеть его
        # надо раньше, чем начнётся тренировка.
        empty_total = db.execute(
            select(func.count(Image.id)).where(
                Image.dataset_id == dataset.id,
                ~Image.id.in_(select(Annotation.image_id)),
            )
        ).scalar_one()
        sizes = db.execute(
            select(Image.width, Image.height, func.count(Image.id))
            .where(Image.dataset_id == dataset.id)
            .group_by(Image.width, Image.height)
            .order_by(func.count(Image.id).desc())
            .limit(4)
        ).all()

        split = _split_arg()
        only_empty = request.args.get("empty") == "1"
        order = request.args.get("sort", "name")
        try:
            limit = min(max(int(request.args.get("limit", 60)), 1), 200)
            offset = max(int(request.args.get("offset", 0)), 0)
        except ValueError:
            limit, offset = 60, 0
        # `class_index` — прежнее имя на один класс; понимаем оба, потому что
        # ссылку с ним человек мог сохранить.
        wanted = request.args.get("classes")
        if not wanted and request.args.get("class_index"):
            wanted = request.args.get("class_index")
        class_ids = _wanted_classes(project.id, db, wanted)

        q = _image_query(
            db, project, dataset_ids=[dataset.id], split=split,
            class_ids=class_ids, only_empty=only_empty,
        )
        matched = db.execute(
            select(func.count()).select_from(q.subquery())
        ).scalar_one()
        q = _ordered(q, order)

        images = db.execute(q.limit(limit).offset(offset)).scalars().all()
        by_image = _shapes_by_image(db, [i.id for i in images])

        return jsonify({
            "dataset": {
                "id": str(dataset.id),
                "name": dataset.name,
                "identifier": dataset.identifier,
                "created_at": dataset.created_at.isoformat(),
            },
            "stats": {
                "images": images_total,
                "annotations": annotations,
                "splits": splits,
                "without_annotations": empty_total,
                "per_image": round(annotations / images_total, 2) if images_total else 0,
                "resolutions": [
                    {"width": w, "height": h, "count": n} for w, h, n in sizes
                ],
            },
            "matched": matched,
            "my_role": _role(db, project),
            "images": [
                _image_row(img, by_image[img.id]) for img in images
            ],
        })
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Судьба датасета: переименование и удаление
# --------------------------------------------------------------------------- #
DATASET_NAME_MAX = 255      # datasets.name — varchar(255)


def _own_dataset(db, project, dataset_id):
    dataset = _get_by_uuid(db, Dataset, dataset_id)
    if dataset is None or dataset.project_id != project.id:
        return None
    return dataset


def _dataset_usage(db, project, dataset):
    """Цена удаления датасета и то, что его держит.

    Держат его только незакрытые таски: те, чьи принятые кадры в нём лежат
    («изменение» правит их на месте), и те, что сдают в него кадры (без
    датасета «готово» молча завело бы новый под именем таски). Закрытая таска
    ничего уже не правит — её кадры такие же данные, как импортированные.

    Собранные наборы не держат: их кадры — жёсткие ссылки на томе, удаление
    исходного файла снимает одну ссылку, и набор читается по-прежнему.
    Строки деления (`train_set_splits`) уходят каскадом, но их никто не
    читает — отчёт набора живёт в его `report.json`. Несобранные наборы,
    выбравшие этот датасет, называем: собравшись, они недосчитаются кадров.
    """
    images = db.execute(
        select(func.count(Image.id)).where(Image.dataset_id == dataset.id)
    ).scalar_one()
    annotations = db.execute(
        select(func.count(Annotation.id))
        .join(Image, Annotation.image_id == Image.id)
        .where(Image.dataset_id == dataset.id)
    ).scalar_one()
    copy = aliased(Image)
    holding = db.execute(
        select(Task.id, Task.name, Task.status, Task.target_dataset_id)
        .where(
            Task.project_id == project.id,
            Task.status != "closed",
            or_(
                Task.target_dataset_id == dataset.id,
                Task.id.in_(
                    select(Image.task_id).where(Image.dataset_id == dataset.id)
                ),
                # Копии его кадров: сдача положит правки на исходники
                Task.id.in_(
                    select(copy.task_id).where(copy.origin_image_id.in_(
                        select(Image.id).where(Image.dataset_id == dataset.id)))
                ),
            ),
        )
        .order_by(Task.name)
    ).all()
    unbuilt = [
        tset.name
        for tset in db.execute(
            select(TrainSet).where(
                TrainSet.project_id == project.id,
                TrainSet.status.in_(UNBUILT_SETS),
            )
        ).scalars()
        if str(dataset.id) in {str(x) for x in ((tset.spec or {}).get("datasets") or [])}
    ]
    return {
        "id": str(dataset.id),
        "name": dataset.name,
        "images": images,
        "annotations": annotations,
        # target — таска сдаёт новые кадры сюда; при слиянии её приёмником станет датасет назначения
        "tasks": [
            {"id": str(tid), "name": name, "status": status, "target": target == dataset.id}
            for tid, name, status, target in holding
        ],
        "unbuilt_sets": unbuilt,
    }


def _transfer_datasets(db, project, source_id, target_id):
    try:
        source_id, target_id = uuid.UUID(str(source_id)), uuid.UUID(str(target_id))
    except (ValueError, AttributeError, TypeError):
        return None, None, (jsonify({"error": "Выберите датасет назначения."}), 400)
    if source_id == target_id:
        return None, None, (jsonify({"error": "Выберите другой датасет."}), 400)
    rows = db.execute(select(Dataset).where(
        Dataset.project_id == project.id, Dataset.id.in_([source_id, target_id]),
    ).order_by(Dataset.id).with_for_update()).scalars().all()
    found = {row.id: row for row in rows}
    if source_id not in found or target_id not in found:
        return None, None, (jsonify({"error": "Датасет не найден в этом проекте."}), 404)
    return found[source_id], found[target_id], None


def _transfer_busy(db, project):
    if db.execute(select(func.count()).select_from(DataprepJob).where(
            DataprepJob.project_id == project.id,
            DataprepJob.status.in_(("queued", "running")))).scalar_one():
        return "Идёт подготовка данных. Дождитесь её окончания."
    if db.execute(select(func.count()).select_from(AgentRun).where(
            AgentRun.project_id == project.id,
            AgentRun.status.in_(("queued", "waiting_gpu", "running")))).scalar_one():
        return "Работает агент разметки. Дождитесь его окончания."
    return None


@bp.post("/api/projects/<code>/datasets/<dataset_id>/move")
def move_dataset_images(code, dataset_id):
    """Перенести выбранные кадры целиком, не меняя их id и разметку."""
    db, project, err = _resolve(code, "editor")
    if err:
        return err
    try:
        data = json_body()
        source, target, err = _transfer_datasets(db, project, dataset_id, data.get("target_dataset_id"))
        if err:
            return err
        raw = data.get("image_ids")
        if not isinstance(raw, list) or not raw:
            return jsonify({"error": "Выберите кадры для переноса."}), 400
        try:
            ids = sorted({uuid.UUID(str(value)) for value in raw})
        except (ValueError, AttributeError, TypeError):
            return jsonify({"error": "Некорректный список кадров."}), 400
        busy = _transfer_busy(db, project)
        if busy:
            return jsonify({"error": busy, "code": "project_busy"}), 409
        # Порции не ограничивают число выбранных кадров; все записываются одной транзакцией.
        for start in range(0, len(ids), 1000):
            batch = ids[start:start + 1000]
            found = db.execute(select(Image.id).where(
                Image.project_id == project.id, Image.dataset_id == source.id, Image.id.in_(batch),
            ).order_by(Image.id).with_for_update()).scalars().all()
            if len(found) != len(batch):
                return jsonify({"error": "Часть выбранных кадров уже не находится в исходном датасете. Обновите страницу."}), 409
            if task_frames.live_copies(db, batch):
                return jsonify({"error": "Часть кадров уже правится в таске. Обновите выбор."}), 409
            db.execute(update(Image).where(Image.id.in_(batch)).values(dataset_id=target.id))
        db.commit()
        return jsonify({"moved": len(ids), "target_id": str(target.id)})
    finally:
        db.close()


def _lock_tasks(db, ids):
    """Замок незакрытых тасок без ожидания: сдача и смена состояния держат строку таски,
    и слияние посреди них увело бы датасет из-под принимаемых кадров. Занята — None."""
    try:
        return db.execute(select(Task.id).where(Task.id.in_(ids)).order_by(Task.id)
                          .with_for_update(nowait=True)).scalars().all()
    except OperationalError:
        db.rollback()
        return None


@bp.post("/api/projects/<code>/datasets/<dataset_id>/merge")
def merge_datasets(code, dataset_id):
    """Перенести все кадры и убрать исходный датасет одной транзакцией.

    Незакрытые таски датасета не мешают (решение 27.11.2026): их принятые кадры
    переезжают вместе с датасетом, а приёмником новых становится датасет назначения.
    Копии кадров в тасках ссылаются на кадр, а не на датасет, — сдадутся на место.
    Замки — сначала таски, потом датасеты: в этом же порядке их берёт «Готово»."""
    db, project, err = _resolve(code, "admin")
    if err:
        return err
    try:
        user = current_user(db)
        source, target, err = _transfer_datasets(db, project, dataset_id, json_body().get("target_dataset_id"))
        if err:
            return err
        held = {uuid.UUID(t["id"]) for t in _dataset_usage(db, project, source)["tasks"]}
        db.rollback()  # отпустить замок датасетов до замка тасок
        locked = _lock_tasks(db, held) if held else []
        if locked is None:
            return jsonify({"error": "Одна из тасок датасета сейчас сдаётся или меняет состояние. Повторите через минуту.",
                            "code": "task_busy"}), 409
        for task_id in locked:
            if video_busy.current(video_busy.task_key(task_id)) is not None:
                return jsonify({"error": "Одна из тасок датасета сдаётся — дождитесь конца.", "code": "task_handover"}), 409
        source, target, err = _transfer_datasets(db, project, dataset_id, json_body().get("target_dataset_id"))
        if err:
            return err
        busy = _transfer_busy(db, project)
        if busy:
            return jsonify({"error": busy, "code": "project_busy"}), 409
        usage = _dataset_usage(db, project, source)
        if {uuid.UUID(t["id"]) for t in usage["tasks"]} - set(locked):
            return jsonify({"error": "Состав тасок датасета изменился. Откройте слияние заново.", "code": "tasks_changed"}), 409
        if usage["unbuilt_sets"]:
            names = ", ".join(usage["unbuilt_sets"])
            return jsonify({"error": f"Датасет выбран в несобранных наборах: {names}. Измените их отбор.", "code": "dataset_in_sets"}), 409
        moved = db.execute(update(Image).where(Image.dataset_id == source.id).values(dataset_id=target.id)).rowcount
        db.execute(update(Image).where(Image.dataset_before_delete == source.id).values(dataset_before_delete=target.id))
        db.execute(update(Task).where(Task.target_dataset_id == source.id).values(target_dataset_id=target.id))
        # В историю тасок: разметчик увидит, куда теперь уходят его кадры
        for task in usage["tasks"]:
            db.add(TaskEvent(task_id=uuid.UUID(task["id"]), user_id=user.id if user else None, kind="dataset_merged",
                             payload={"from": source.name, "to": target.name, "target": task["target"]}))
        db.delete(source)
        db.commit()
        # Открытые страницы тасок перечитают приёмник сразу (s — как смена состава)
        for task in usage["tasks"]:
            live.notify(db, "task", uuid.UUID(task["id"]), project.id, u=str(user.id), s="dataset")
        return jsonify({"moved": moved, "target_id": str(target.id), "tasks": len(usage["tasks"])})
    finally:
        db.close()


@bp.patch("/api/projects/<code>/datasets/<dataset_id>")
def rename_dataset(code, dataset_id):
    """Имя — подпись для людей, поэтому правит его редактор. Идентификатор не
    трогаем: он уходит в пути выгрузок и в ссылки, а имя — нет."""
    db, project, err = _resolve(code, "editor")
    if err:
        return err
    try:
        dataset = _own_dataset(db, project, dataset_id)
        if dataset is None:
            return jsonify({"error": "Датасет не найден."}), 404
        name = str_field(json_body(), "name", max_len=4096)
        if not name:
            return jsonify({"error": "Укажите название датасета."}), 400
        if len(name) > DATASET_NAME_MAX:
            return jsonify({
                "error": f"Название длиннее {DATASET_NAME_MAX} символов."
            }), 400
        dataset.name = name
        db.commit()
        return jsonify({"id": str(dataset.id), "name": dataset.name})
    finally:
        db.close()


@bp.get("/api/projects/<code>/datasets/<dataset_id>/usage")
def dataset_usage(code, dataset_id):
    db, project, err = _resolve(code, "admin")
    if err:
        return err
    try:
        dataset = _own_dataset(db, project, dataset_id)
        if dataset is None:
            return jsonify({"error": "Датасет не найден."}), 404
        return jsonify(_dataset_usage(db, project, dataset))
    finally:
        db.close()


def _remove_files(project_id, rows):
    """Файлы кадров — после записи в базе, отдельным потоком: у датасета на
    двенадцать тысяч кадров это тридцать шесть тысяч удалений, и ждать их
    ответом незачем. Не удалился файл — осиротевший файл, а не битая запись."""
    for image_id, task_id in rows:
        base = config.image_base_dir(project_id, task_id)
        for sub in ("images", "thumbs", "preview"):
            try:
                os.remove(os.path.join(base, sub, f"{image_id}.jpg"))
            except OSError:
                pass


@bp.delete("/api/projects/<code>/datasets/<dataset_id>")
def delete_dataset(code, dataset_id):
    """Удаление датасета уносит его кадры и их разметку.

    Уровень владельца: это необратимо и трогает работу всех разметчиков.
    Держащие таски дают 409 с их именами, а не молчаливый отказ: интерфейс
    называет их заранее, но ходить в API можно и мимо него. Кадры не
    отвязываем, а удаляем: кадр без датасета — черновик таски, и превращать
    данные в черновики значило бы оставить мусор, которого никто не увидит.
    """
    db, project, err = _resolve(code, "admin")
    if err:
        return err
    try:
        dataset = _own_dataset(db, project, dataset_id)
        if dataset is None:
            return jsonify({"error": "Датасет не найден."}), 404
        usage = _dataset_usage(db, project, dataset)
        if usage["tasks"]:
            names = ", ".join(t["name"] for t in usage["tasks"])
            return jsonify({
                "error": f"Датасет держат незакрытые таски: {names}. Закройте их.",
                "code": "dataset_held",
                **usage,
            }), 409
        # Сборка набора и агент читают файлы кадров: стирать их под работающим нельзя.
        busy = []
        if db.execute(select(func.count()).select_from(DataprepJob).where(
                DataprepJob.project_id == project.id,
                DataprepJob.status.in_(("queued", "running")))).scalar_one():
            busy.append("идёт подготовка данных")
        if db.execute(select(func.count()).select_from(AgentRun).where(
                AgentRun.project_id == project.id,
                AgentRun.status.in_(("queued", "waiting_gpu", "running")))).scalar_one():
            busy.append("работает агент разметки")
        if busy:
            return jsonify({
                "error": f"Сейчас {', '.join(busy)}. Дождитесь окончания и удалите датасет.",
                "code": "project_busy",
            }), 409
        rows = db.execute(
            select(Image.id, Image.task_id).where(Image.dataset_id == dataset.id)
        ).all()
        # Кадры и всё, что на них висит (разметка, таги, векторы, деления
        # наборов), уходят каскадом от датасета — одним запросом базы.
        db.delete(dataset)
        db.commit()
        threading.Thread(
            target=_remove_files, args=(project.id, rows), daemon=True
        ).start()
        return jsonify({"ok": True, **{k: usage[k] for k in ("images", "annotations")}})
    finally:
        db.close()


_PREVIEW_LOCKS = {}
_PREVIEW_GUARD = threading.Lock()


def _make_preview(image_id, src, dest):
    """Промежуточный размер под режим просмотра — делаем при первом запросе.

    Оригинал в 670 КБ там избыточен, а превью в 320 px мало. Ленивая
    генерация избавляет от перегона уже импортированных датасетов.
    """
    with _PREVIEW_GUARD:
        lock = _PREVIEW_LOCKS.setdefault(str(image_id), threading.Lock())
    with lock:
        if os.path.exists(dest):
            return dest
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        try:
            from PIL import Image as PilImage

            with PilImage.open(src) as img:
                small = img.convert("RGB")
                small.thumbnail(
                    (config.PREVIEW_MAX_SIDE, config.PREVIEW_MAX_SIDE),
                    PilImage.LANCZOS,
                )
                small.save(dest, "JPEG", quality=config.PREVIEW_QUALITY)
        except Exception:  # noqa: BLE001
            return None
        return dest


def _serve(image_id, kind):
    db = SessionLocal()
    try:
        user = current_user(db)
        if user is None:
            return jsonify({"error": "Не выполнен вход."}), 401
        image = _get_by_uuid(db, Image, image_id)
        if image is None:
            return jsonify({"error": "Изображение не найдено."}), 404
        project = db.get(Project, image.project_id)
        if not has_role(role_in(db, user, project), "viewer"):
            return jsonify({"error": "Нет доступа к проекту."}), 403

        # Кадр таски лежит под её каталогом и остаётся там после принятия.
        base = config.image_base_dir(image.project_id, image.task_id)
        original = os.path.join(base, "images", f"{image.id}.jpg")
        if kind == "thumb":
            path = os.path.join(base, "thumbs", f"{image.id}.jpg")
        elif kind == "preview":
            path = os.path.join(base, "preview", f"{image.id}.jpg")
            if not os.path.exists(path):
                fits = (
                    (image.width or 0) <= config.PREVIEW_MAX_SIDE
                    and (image.height or 0) <= config.PREVIEW_MAX_SIDE
                )
                # Мельче промежуточного размера пережимать нечего.
                if fits or _make_preview(image.id, original, path) is None:
                    path = original
        else:
            path = original

        if not os.path.exists(path):
            return jsonify({"error": "Файл не найден."}), 404
        resp = send_file(path, mimetype="image/jpeg", conditional=True)
        # Файл назван по uuid и никогда не меняется, поэтому переспрашивать
        # сервер незачем. Без этого заголовка браузер ходит за каждым превью
        # при каждой прокрутке галереи.
        resp.headers["Cache-Control"] = "private, max-age=31536000, immutable"
        return resp
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Классы и суперклассы проекта
#
# class_index не редактируется: это номер класса в выгруженном data.yaml, и
# менять его задним числом значит рассогласовать проект с уже обученными
# моделями. Порядок для экспорта задаётся при выгрузке (блок 4).
# --------------------------------------------------------------------------- #
def _class_json(row, annotations, superclass, class_tags=()):
    return {
        "id": str(row.id),
        "class_index": row.class_index,
        "name": row.name,
        "color": row.color,
        "superclass_id": str(row.superclass_id) if row.superclass_id else None,
        "superclass_name": superclass.name if superclass is not None else None,
        "tags": [{"id": str(t.id), "name": t.name} for t in class_tags],
        "annotations": annotations,
    }


# Таги классов — свой справочник (решение 27.11.2026), не таги кадров.
CLASS_TAG_MAX = 64
CLASS_TAGS_PER_CLASS = 32


def _tags_by_class(db, class_ids):
    """class_id -> таги по имени. Тагов у класса может не быть вовсе."""
    out = {}
    if not class_ids:
        return out
    for cid, t in db.execute(
        select(LabelClassTag.class_id, ClassTag)
        .join(ClassTag, ClassTag.id == LabelClassTag.tag_id)
        .where(LabelClassTag.class_id.in_(class_ids))
        .order_by(func.lower(ClassTag.name))
    ).all():
        out.setdefault(cid, []).append(t)
    return out


def _tag_names(data):
    """Имена тагов из тела без пустых и повторов без учёта регистра; строка ошибки — отказ."""
    raw = data.get("tags")
    if not isinstance(raw, list):
        return None, "Таги класса — список названий."
    names, seen = [], set()
    for item in raw:
        if not isinstance(item, str):
            return None, "Таги класса — список названий."
        name = " ".join(item.split())
        if not name or name.lower() in seen:
            continue
        if len(name) > CLASS_TAG_MAX:
            return None, f"Название тага длиннее {CLASS_TAG_MAX} символов."
        seen.add(name.lower())
        names.append(name)
    if len(names) > CLASS_TAGS_PER_CLASS:
        return None, f"У класса не больше {CLASS_TAGS_PER_CLASS} тагов."
    return names, None


def _set_class_tags(db, project, row, names, user):
    """Таги класса — ровно эти имена: найденные без учёта регистра или новые в справочнике."""
    known = {
        t.name.lower(): t for t in db.execute(
            select(ClassTag).where(ClassTag.project_id == project.id,
                                   func.lower(ClassTag.name).in_([n.lower() for n in names] or [""]))
        ).scalars()
    }
    wanted = []
    for name in names:
        tag = known.get(name.lower())
        if tag is None:
            tag = ClassTag(project_id=project.id, name=name, created_by=user.id)
            db.add(tag)
            known[name.lower()] = tag
        wanted.append(tag)
    db.flush()
    db.execute(LabelClassTag.__table__.delete().where(LabelClassTag.class_id == row.id))
    for tag in wanted:
        db.add(LabelClassTag(class_id=row.id, tag_id=tag.id))
    return sorted(wanted, key=lambda t: t.name.lower())


# classes.name и superclasses.name — varchar(128). Длинное имя без проверки
# роняло вставку в базе, и человек видел 500 вместо слов.
NAME_MAX = 128


def _name_taken(db, model, project_id, name, exclude=None):
    """Строка с тем же именем без учёта регистра: «Night» и «night» — один таг."""
    q = select(model).where(model.project_id == project_id,
                            func.lower(model.name) == name.lower())
    if exclude is not None:
        q = q.where(model.id != exclude)
    return db.execute(q).scalars().first()


def _long_name(name):
    """Ответ 400 на слишком длинное имя, или None."""
    if len(name) > NAME_MAX:
        return jsonify({"error": f"Название длиннее {NAME_MAX} символов."}), 400
    return None


@bp.get("/api/projects/<code>/classes")
def list_classes(code):
    db, project, err = _resolve(code)
    if err:
        return err
    try:
        supers = db.execute(
            select(Superclass).where(Superclass.project_id == project.id)
            .order_by(Superclass.name)
        ).scalars().all()
        by_id = {s.id: s for s in supers}

        role = role_in(db, current_user(db), project)
        rows = db.execute(
            select(LabelClass).where(LabelClass.project_id == project.id)
            .order_by(LabelClass.class_index)
        ).scalars().all()
        # `?dataset=` — счёт разметки в том множестве, которое смотрят: отбор
        # классов на странице датасета показывал «Человек 87» по всему проекту,
        # а на кадрах датасета человека не было вовсе — «Найдено 0».
        # `any` — все датасеты сразу (сетка «Все кадры»). Без параметра —
        # весь проект вместе с тасками: это цена класса, её видит «Классы».
        counts_q = (
            select(Annotation.class_id, func.count(Annotation.id))
            .where(Annotation.class_id.in_([r.id for r in rows] or [None]))
            .group_by(Annotation.class_id)
        )
        scope = request.args.get("dataset")
        if scope:
            counts_q = counts_q.join(Image, Image.id == Annotation.image_id)
            if scope == "any":
                counts_q = counts_q.where(Image.dataset_id.isnot(None))
            else:
                ds = _get_by_uuid(db, Dataset, scope)
                if ds is None or ds.project_id != project.id:
                    return jsonify({"error": "Датасет не найден."}), 404
                counts_q = counts_q.where(Image.dataset_id == ds.id)
        counts = dict(db.execute(counts_q).all()) if rows else {}

        # Экрану «Классы» — кадры и сплиты; считаются только кадры датасетов, черновики тасок — нет
        spread = {}
        if not scope and rows:
            for cid, split, boxes, images in db.execute(
                select(Annotation.class_id, Image.split, func.count(Annotation.id),
                       func.count(func.distinct(Image.id)))
                .join(Image, Image.id == Annotation.image_id)
                .where(Image.project_id == project.id, Image.dataset_id.isnot(None))
                .group_by(Annotation.class_id, Image.split)
            ).all():
                row = spread.setdefault(cid, {"images": 0, "split": {"train": 0, "val": 0, "other": 0}})
                row["split"][split if split in ("train", "val") else "other"] += boxes
                row["images"] += images  # кадр лежит ровно в одном сплите — суммы не задваиваются

        def extra(r):
            if scope:
                return {}
            return spread.get(r.id, {"images": 0, "split": {"train": 0, "val": 0, "other": 0}})

        tagged = _tags_by_class(db, [r.id for r in rows])
        class_tags = db.execute(
            select(ClassTag).where(ClassTag.project_id == project.id).order_by(func.lower(ClassTag.name))
        ).scalars().all()
        return jsonify({
            "classes": [
                {**_class_json(r, counts.get(r.id, 0), by_id.get(r.superclass_id), tagged.get(r.id, ())),
                 **extra(r)}
                for r in rows
            ],
            # Справочник целиком: таг без классов виден, его можно убрать или раздать снова
            "class_tags": [
                {"id": str(t.id), "name": t.name,
                 "classes": sum(1 for r in rows if any(x.id == t.id for x in tagged.get(r.id, ())))}
                for t in class_tags
            ],
            "superclasses": [
                {
                    "id": str(s.id),
                    "name": s.name,
                    "color": s.color,
                    "classes": sum(1 for r in rows if r.superclass_id == s.id),
                }
                for s in supers
            ],
            "can_edit": has_role(role, "editor"),
            # Судьба класса — уровня владельца проекта: удаление и перенос
            # разметки трогают работу всех разметчиков сразу и необратимы.
            # Создание, переименование и цвет остаются у редактора.
            "can_manage": has_role(role, "admin"),
        })
    finally:
        db.close()


@bp.post("/api/projects/<code>/classes")
def create_class(code):
    db, project, err = _resolve(code, "editor")
    if err:
        return err
    try:
        # Импорт заводит классы с номерами из архива — ручной класс на них налетел бы.
        if project.status == "importing":
            return jsonify({"error": "Идёт импорт архива — классы появятся после него."}), 409
        data = json_body()
        name = str_field(data, "name", max_len=4096)
        color = color_field(data, "color", label="Цвет")
        if not name:
            return jsonify({"error": "Укажите название класса."}), 400
        if _long_name(name):
            return _long_name(name)
        names, bad = _tag_names(data) if "tags" in data else ([], None)
        if bad:
            return jsonify({"error": bad}), 400
        # Дубль по имени неразличим в списках и в data.yaml; отдаём существующий.
        taken = _name_taken(db, LabelClass, project.id, name)
        if taken is not None:
            sc = db.get(Superclass, taken.superclass_id) if taken.superclass_id else None
            return jsonify({"error": f"Класс «{taken.name}» уже есть.", "code": "name_taken",
                            "class": _class_json(taken, 0, sc, _tags_by_class(db, [taken.id]).get(taken.id, ()))}), 409
        # Номер выдаём сами и НИКОГДА не переиспользуем освободившийся:
        # `class_index` уходит в мету выгрузки, и «3 = Шпала» из прошлого
        # экспорта не должно однажды означать «3 = Опора». Дырки в нумерации
        # ничего не стоят — `export_id` в выгрузке всё равно считается заново
        # от нуля (common/selection.py), а номер здесь лишь опознавательный.
        #
        # Отметка у проекта, а не `max + 1` по живым классам: удаление самого
        # верхнего класса снова освобождало бы его номер, а это тот же случай.
        class_index = db.execute(
            update(Project)
            .where(Project.id == project.id)
            .values(next_class_index=Project.next_class_index + 1)
            .returning(Project.next_class_index)
        ).scalar_one() - 1
        superclass_id = _superclass_arg(db, project, data)

        user = current_user(db)
        row = LabelClass(
            project_id=project.id,
            superclass_id=superclass_id,
            class_index=class_index,
            name=name,
            color=color or PALETTE[class_index % len(PALETTE)],
            created_by=user.id,
        )
        db.add(row)
        db.flush()
        class_tags = _set_class_tags(db, project, row, names, user) if names else []
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return jsonify({"error": "Этот таг только что завели в соседнем окне — сохраните ещё раз."}), 409
        # Открытые редакторы держат список классов в памяти и адресуют боксы
        # номером класса: без этого нового класса там не будет до перезагрузки.
        live.notify(db, "classes", project.id, project.id)
        sc = db.get(Superclass, superclass_id) if superclass_id else None
        return jsonify(_class_json(row, 0, sc, class_tags)), 201
    finally:
        db.close()


def _superclass_arg(db, project, data):
    """superclass_id из тела: пустая строка и null одинаково значат «без группы»."""
    raw = data.get("superclass_id")
    if not raw:
        return None
    try:
        sid = uuid.UUID(str(raw))
    except ValueError:
        return None
    sc = db.get(Superclass, sid)
    return sc.id if sc is not None and sc.project_id == project.id else None


@bp.patch("/api/projects/<code>/classes/<class_id>")
def update_class(code, class_id):
    db, project, err = _resolve(code, "editor")
    if err:
        return err
    try:
        row = _get_by_uuid(db, LabelClass, class_id)
        if row is None or row.project_id != project.id:
            return jsonify({"error": "Класс не найден."}), 404
        data = json_body()
        color = color_field(data, "color", label="Цвет")
        if "name" in data:
            name = str_field(data, "name", max_len=4096)
            if not name:
                return jsonify({"error": "Название не может быть пустым."}), 400
            if _long_name(name):
                return _long_name(name)
            if _name_taken(db, LabelClass, project.id, name, exclude=row.id):
                return jsonify({"error": "Класс с таким названием уже есть."}), 409
            row.name = name
        if color:
            row.color = color
        if "superclass_id" in data:
            row.superclass_id = _superclass_arg(db, project, data)
        if "tags" in data:
            names, bad = _tag_names(data)
            if bad:
                db.rollback()
                return jsonify({"error": bad}), 400
            _set_class_tags(db, project, row, names, current_user(db))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return jsonify({"error": "Этот таг только что завели в соседнем окне — сохраните ещё раз."}), 409
        live.notify(db, "classes", project.id, project.id)
        count = db.execute(
            select(func.count()).select_from(Annotation)
            .where(Annotation.class_id == row.id)
        ).scalar_one()
        sc = db.get(Superclass, row.superclass_id) if row.superclass_id else None
        return jsonify(_class_json(row, count, sc, _tags_by_class(db, [row.id]).get(row.id, ())))
    finally:
        db.close()


# Наборы, до которых сборка ещё не дошла: их `spec` читается в момент сборки,
# а не создания, поэтому удалённый класс успевает исчезнуть у них из-под ног.
UNBUILT_SETS = ("draft", "queued", "building")


def _track_ids(db, cls_id):
    return db.execute(
        select(VideoTrack.id).where(VideoTrack.class_id == cls_id)
    ).scalars().all()


def _video_cond(cls_id, track_ids):
    """Разметка ролика, которую утащит за собой этот класс.

    Через ИЛИ, а не по одному полю: ключ трека гибнет двумя путями — своим
    `class_id` и каскадом от трека. Классы у ключа и у его трека обязаны
    совпадать, но условие, полагающееся на это, врало бы ровно там, где они
    разошлись.
    """
    cond = VideoAnnotation.class_id == cls_id
    if track_ids:
        cond = or_(cond, VideoAnnotation.track_id.in_(track_ids))
    return cond


def _class_usage(db, project, cls, target=None):
    """Всё, что класс держит на себе, — по трём таблицам, которые на него
    ссылаются каскадом.

    Считать одни `annotations` было мало: на `classes.id` висят ещё
    `video_tracks` и `video_annotations`. Класс, размеченный только в несданных
    роликах, показывал «0 разметок», а удаление молча уносило чужие треки
    целиком — вместе с ключевыми кадрами, которые ставили руками.
    """
    track_ids = _track_ids(db, cls.id)
    cond = _video_cond(cls.id, track_ids)

    def count(model, *where):
        return db.execute(
            select(func.count()).select_from(model).where(*where)
        ).scalar_one()

    videos = set(db.execute(
        select(VideoTrack.video_id).where(VideoTrack.class_id == cls.id).distinct()
    ).scalars())
    videos |= set(db.execute(
        select(VideoAnnotation.video_id).where(cond).distinct()
    ).scalars())

    tasks = []
    if videos:
        rows = db.execute(
            select(Task.id, Task.name, Task.status)
            .join(TaskVideo, TaskVideo.task_id == Task.id)
            .where(TaskVideo.id.in_(videos))
            .distinct()
        ).all()
        tasks = [
            {"id": str(tid), "name": name, "status": status}
            for tid, name, status in rows
        ]

    # Наборы держат отбор списком uuid в `spec`; наборов в проекте десятки,
    # поэтому читаем их и сверяем на месте, а не выражением по JSON, которое
    # разошлось бы между PostgreSQL и SQLite в тестах.
    in_sets, unbuilt = 0, []
    for tset in db.execute(
        select(TrainSet).where(TrainSet.project_id == project.id)
    ).scalars():
        picked = {str(x) for x in ((tset.spec or {}).get("classes") or [])}
        if str(cls.id) not in picked:
            continue
        in_sets += 1
        if tset.status in UNBUILT_SETS:
            unbuilt.append(tset.name)

    out = {
        "class_id": str(cls.id),
        "name": cls.name,
        "annotations": count(Annotation, Annotation.class_id == cls.id),
        "video_tracks": len(track_ids),
        "video_keys": count(
            VideoAnnotation, cond, VideoAnnotation.track_id.isnot(None)
        ),
        "video_singles": count(
            VideoAnnotation, cond, VideoAnnotation.track_id.is_(None)
        ),
        "tasks": tasks,
        "train_sets": in_sets,
        "unbuilt_sets": unbuilt,
    }
    if target is not None:
        # Кадры, где разметка обоих классов уже есть: после слияния там будут
        # дубли. Только изображения — у ролика «кадр с обоими классами» без
        # прогона интерполяции не сосчитать, и число вышло бы заниженным,
        # то есть врущим.
        mine = select(Annotation.image_id).where(
            Annotation.class_id == cls.id
        ).distinct()
        theirs = select(Annotation.image_id).where(
            Annotation.class_id == target.id
        ).distinct()
        out["overlap_images"] = db.execute(
            select(func.count()).select_from(mine.intersect(theirs).subquery())
        ).scalar_one()
        out["target_id"] = str(target.id)
    return out


def _target_arg(db, project, raw):
    """Целевой класс переноса: (класс, ошибка)."""
    target = _get_by_uuid(db, LabelClass, raw) if raw else None
    if target is None or target.project_id != project.id:
        return None, (jsonify({"error": "Целевой класс не найден."}), 404)
    return target, None


@bp.get("/api/projects/<code>/classes/<class_id>/usage")
def class_usage(code, class_id):
    """Чем занят класс — до того, как человек решит его судьбу.

    Отдельной ручкой, а не полем в списке классов: список зовётся при каждом
    открытии вкладки, а эти счётчики лезут во все таски проекта и нужны раз в
    месяц. И не через 409 у DELETE: чтобы узнать, стоит ли НЕ удалять, звать
    удаление — странный способ спрашивать.
    """
    db, project, err = _resolve(code)
    if err:
        return err
    try:
        row = _get_by_uuid(db, LabelClass, class_id)
        if row is None or row.project_id != project.id:
            return jsonify({"error": "Класс не найден."}), 404
        target = None
        raw = request.args.get("target")
        if raw:
            target, bad = _target_arg(db, project, raw)
            if bad:
                return bad
        return jsonify(_class_usage(db, project, row, target))
    finally:
        db.close()


@bp.post("/api/projects/<code>/classes/<class_id>/move")
def move_class(code, class_id):
    """Отдать разметку класса другому классу.

    Одна ручка на два применения: слияние (`delete_source`) и переназначение,
    оставляющее класс пустым. Это один и тот же `UPDATE`, и разделять его на
    два кода незачем.

    Синхронно и одной транзакцией: три `UPDATE` по индексированным полям — это
    секунды даже на полумиллионе строк, а транзакция даёт то, чего воркер даром
    не даст, — либо переехали все три таблицы, либо ни одна. Класс, переехавший
    наполовину, был бы хуже любого ожидания.
    """
    db, project, err = _resolve(code, "admin")
    if err:
        return err
    try:
        row = _get_by_uuid(db, LabelClass, class_id)
        if row is None or row.project_id != project.id:
            return jsonify({"error": "Класс не найден."}), 404
        data = json_body()
        target, bad = _target_arg(db, project, data.get("target_id"))
        if bad:
            return bad
        if target.id == row.id:
            return jsonify({"error": "Класс совпадает с целевым."}), 400

        usage = _class_usage(db, project, row, target)
        user = current_user(db)

        # Порядок важен: список треков берём ДО того, как у них сменится класс,
        # и ключи двигаем по номеру трека, а не по классу. Иначе ключ, у
        # которого класс разошёлся с треком, остался бы висеть на исходном
        # классе — и удаление этого класса снесло бы ключевые кадры только что
        # перенесённого трека.
        track_ids = _track_ids(db, row.id)
        if track_ids:
            db.execute(
                update(VideoAnnotation)
                .where(VideoAnnotation.track_id.in_(track_ids))
                .values(class_id=target.id)
            )
        db.execute(
            update(VideoAnnotation)
            .where(VideoAnnotation.class_id == row.id)
            .values(class_id=target.id)
        )
        db.execute(
            update(VideoTrack)
            .where(VideoTrack.class_id == row.id)
            .values(class_id=target.id)
        )
        # Версия затронутых кадров растёт: открытый редактор со старыми
        # классами получит 409 и не откатит перенос своим сохранением.
        db.execute(
            update(Image)
            .where(Image.id.in_(select(Annotation.image_id).where(Annotation.class_id == row.id)))
            .values(**task_frames.rev_bump())
        )
        db.execute(
            update(Annotation)
            .where(Annotation.class_id == row.id)
            .values(class_id=target.id)
        )

        # В ленту затронутых тасок: разметчик увидит, почему его треки вдруг
        # называются иначе. У датасетных разметок такой ленты нет, и следа от
        # переноса там не останется — это названная цена, а не недосмотр.
        for task in usage["tasks"]:
            if task["status"] == "closed":
                continue
            db.add(TaskEvent(
                task_id=uuid.UUID(task["id"]),
                user_id=user.id if user else None,
                kind="class_moved",
                payload={
                    "from": row.name,
                    "to": target.name,
                    "tracks": usage["video_tracks"],
                    "keys": usage["video_keys"],
                },
            ))

        deleted = bool(data.get("delete_source"))
        if deleted:
            db.delete(row)
        db.commit()
        live.notify(db, "classes", project.id, project.id)
        return jsonify({
            "ok": True,
            "moved": {k: usage[k] for k in
                      ("annotations", "video_tracks", "video_keys",
                       "video_singles")},
            "overlap_images": usage.get("overlap_images", 0),
            "source_deleted": deleted,
            "target_id": str(target.id),
        })
    finally:
        db.close()


@bp.delete("/api/projects/<code>/classes/<class_id>")
def delete_class(code, class_id):
    db, project, err = _resolve(code, "admin")
    if err:
        return err
    try:
        row = _get_by_uuid(db, LabelClass, class_id)
        if row is None or row.project_id != project.id:
            return jsonify({"error": "Класс не найден."}), 404
        usage = _class_usage(db, project, row)
        total = (usage["annotations"] + usage["video_tracks"]
                 + usage["video_keys"] + usage["video_singles"])
        # У класса CASCADE на все три таблицы: без явного подтверждения молча
        # стёрлись бы и боксы, и чужие треки. Числа возвращаем, чтобы тот, кто
        # ходит в API мимо интерфейса, тоже услышал цену.
        if total and request.args.get("confirm") != "1":
            return jsonify({
                "error": (
                    f"Вместе с классом будет удалено: разметок "
                    f"{usage['annotations']}, треков {usage['video_tracks']}, "
                    f"ключевых кадров {usage['video_keys']}."
                ),
                "code": "confirm_required",
                **usage,
            }), 409
        touched = list(db.execute(
            select(Annotation.image_id).where(Annotation.class_id == row.id).distinct()
        ).scalars())
        db.delete(row)
        db.flush()
        if touched:
            # Разметка кадров изменилась мимо редактора: версия растёт, статус — по остатку.
            db.execute(
                update(Image).where(Image.id.in_(touched))
                .values(**task_frames.rev_bump())
            )
            task_frames.settle_status(db, touched)
        db.commit()
        live.notify(db, "classes", project.id, project.id)
        return jsonify({
            "ok": True,
            "deleted_annotations": usage["annotations"],
            "deleted_tracks": usage["video_tracks"],
            "deleted_keys": usage["video_keys"],
            "deleted_singles": usage["video_singles"],
        })
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Таги
# --------------------------------------------------------------------------- #
@bp.get("/api/projects/<code>/tags")
def list_tags(code):
    db, project, err = _resolve(code)
    if err:
        return err
    try:
        rows = tags.project_tags(db, project.id)
        # Забракованные кадры под тагом не числятся. Связь в image_tags их
        # переживает — кадр помечают до того, как решат, что он негодный, —
        # и таг показывал 103 кадра там, где живых 98. Число рядом с тагом
        # читают перед удалением: оно должно означать то, что можно потерять.
        counts = dict(db.execute(
            select(ImageTag.tag_id, func.count(ImageTag.image_id))
            .join(Image, Image.id == ImageTag.image_id)
            .where(
                ImageTag.tag_id.in_([r.id for r in rows] or [None]),
                Image.task_status != "deleted",
            )
            .group_by(ImageTag.tag_id)
        ).all()) if rows else {}
        return jsonify({
            "tags": [
                {**tags.view(r), "images": counts.get(r.id, 0)} for r in rows
            ],
            "can_edit": has_role(_role(db, project), "editor"),
        })
    finally:
        db.close()


@bp.post("/api/projects/<code>/tags")
def create_tag(code):
    db, project, err = _resolve(code, "editor")
    if err:
        return err
    try:
        name = str_field(json_body(), "name", max_len=4096)
        if not name:
            return jsonify({"error": "Укажите название тага."}), 400
        if len(name) > 64:
            return jsonify({"error": "Название тага длиннее 64 символов."}), 400
        # Тот же таг, заведённый дважды из двух окон, — обычное дело: чип-пикер
        # создаёт таг по ходу разметки. Отдаём существующий, а не ошибку.
        row = _name_taken(db, Tag, project.id, name)
        if row is None:
            row = Tag(project_id=project.id, name=name,
                      created_by=current_user(db).id)
            db.add(row)
            try:
                db.commit()
            except IntegrityError:
                # Тот же таг успели создать из соседнего окна — отдаём его.
                db.rollback()
                row = db.execute(
                    select(Tag).where(Tag.project_id == project.id, Tag.name == name)
                ).scalar_one()
        return jsonify(tags.view(row)), 201
    finally:
        db.close()


@bp.patch("/api/projects/<code>/tags/<tag_id>")
def rename_tag(code, tag_id):
    db, project, err = _resolve(code, "editor")
    if err:
        return err
    try:
        row = _get_by_uuid(db, Tag, tag_id)
        if row is None or row.project_id != project.id:
            return jsonify({"error": "Таг не найден."}), 404
        name = str_field(json_body(), "name", max_len=4096)
        if not name:
            return jsonify({"error": "Укажите название тага."}), 400
        if len(name) > 64:
            return jsonify({"error": "Название тага длиннее 64 символов."}), 400
        if _name_taken(db, Tag, project.id, name, exclude=row.id):
            return jsonify({"error": "Таг с таким названием уже есть."}), 409
        row.name = name
        db.commit()
        return jsonify(tags.view(row))
    finally:
        db.close()


@bp.get("/api/projects/<code>/tags/<tag_id>/usage")
def tag_usage(code, tag_id):
    db, project, err = _resolve(code)
    if err:
        return err
    try:
        row = _get_by_uuid(db, Tag, tag_id)
        if row is None or row.project_id != project.id:
            return jsonify({"error": "Таг не найден."}), 404
        return jsonify(tags.usage(db, row.id))
    finally:
        db.close()


@bp.delete("/api/projects/<code>/tags/<tag_id>")
def delete_tag(code, tag_id):
    db, project, err = _resolve(code, "editor")
    if err:
        return err
    try:
        row = _get_by_uuid(db, Tag, tag_id)
        if row is None or row.project_id != project.id:
            return jsonify({"error": "Таг не найден."}), 404
        used = tags.usage(db, row.id)
        # Таг с CASCADE уносит только свои связи — кадры целы. Но набор,
        # собранный по этому тагу, после удаления соберётся из пустоты, и это
        # надо услышать заранее, а не по нулям в отчёте.
        if used["images"] + used["videos"] and request.args.get("confirm") != "1":
            return jsonify({
                "error": (
                    f"Таг снимется с кадров — {used['images']}, "
                    f"с роликов — {used['videos']}. Строки сборки, которые "
                    "брали кадры по нему, останутся пустыми."
                ),
                "code": "confirm_required",
                **used,
            }), 409
        db.delete(row)
        db.commit()
        return jsonify({"ok": True, **used})
    finally:
        db.close()


@bp.patch("/api/projects/<code>/class-tags/<tag_id>")
def rename_class_tag(code, tag_id):
    db, project, err = _resolve(code, "editor")
    if err:
        return err
    try:
        row = _get_by_uuid(db, ClassTag, tag_id)
        if row is None or row.project_id != project.id:
            return jsonify({"error": "Таг классов не найден."}), 404
        name = " ".join(str_field(json_body(), "name", max_len=4096).split())
        if not name:
            return jsonify({"error": "Укажите название тага."}), 400
        if len(name) > CLASS_TAG_MAX:
            return jsonify({"error": f"Название тага длиннее {CLASS_TAG_MAX} символов."}), 400
        if _name_taken(db, ClassTag, project.id, name, exclude=row.id):
            return jsonify({"error": "Таг классов с таким названием уже есть."}), 409
        row.name = name
        db.commit()
        live.notify(db, "classes", project.id, project.id)
        return jsonify({"id": str(row.id), "name": row.name})
    finally:
        db.close()


@bp.delete("/api/projects/<code>/class-tags/<tag_id>")
def delete_class_tag(code, tag_id):
    db, project, err = _resolve(code, "editor")
    if err:
        return err
    try:
        row = _get_by_uuid(db, ClassTag, tag_id)
        if row is None or row.project_id != project.id:
            return jsonify({"error": "Таг классов не найден."}), 404
        # Классы и разметка целы: CASCADE уносит только связи с тагом.
        freed = db.execute(
            select(func.count()).select_from(LabelClassTag).where(LabelClassTag.tag_id == row.id)
        ).scalar_one()
        db.delete(row)
        db.commit()
        live.notify(db, "classes", project.id, project.id)
        return jsonify({"ok": True, "classes_untagged": freed})
    finally:
        db.close()


@bp.post("/api/projects/<code>/superclasses")
def create_superclass(code):
    db, project, err = _resolve(code, "editor")
    if err:
        return err
    try:
        data = json_body()
        name = str_field(data, "name", max_len=4096)
        color = color_field(data, "color", label="Цвет")
        if not name:
            return jsonify({"error": "Укажите название суперкласса."}), 400
        if _long_name(name):
            return _long_name(name)
        if _name_taken(db, Superclass, project.id, name):
            return jsonify({"error": "Такой суперкласс уже есть."}), 409
        taken = db.execute(
            select(func.count()).select_from(Superclass)
            .where(Superclass.project_id == project.id)
        ).scalar_one()
        row = Superclass(
            project_id=project.id,
            name=name,
            color=color or PALETTE[taken % len(PALETTE)],
            created_by=current_user(db).id,
        )
        db.add(row)
        db.commit()
        return jsonify({"id": str(row.id), "name": row.name, "color": row.color,
                        "classes": 0}), 201
    finally:
        db.close()


@bp.patch("/api/projects/<code>/superclasses/<sc_id>")
def update_superclass(code, sc_id):
    db, project, err = _resolve(code, "editor")
    if err:
        return err
    try:
        row = _get_by_uuid(db, Superclass, sc_id)
        if row is None or row.project_id != project.id:
            return jsonify({"error": "Суперкласс не найден."}), 404
        data = json_body()
        color = color_field(data, "color", label="Цвет")
        if "name" in data:
            name = str_field(data, "name", max_len=4096)
            if not name:
                return jsonify({"error": "Название не может быть пустым."}), 400
            if _long_name(name):
                return _long_name(name)
            if _name_taken(db, Superclass, project.id, name, exclude=row.id):
                return jsonify({"error": "Такой суперкласс уже есть."}), 409
            row.name = name
        if color:
            row.color = color
        db.commit()
        return jsonify({"id": str(row.id), "name": row.name, "color": row.color})
    finally:
        db.close()


@bp.delete("/api/projects/<code>/superclasses/<sc_id>")
def delete_superclass(code, sc_id):
    db, project, err = _resolve(code, "editor")
    if err:
        return err
    try:
        row = _get_by_uuid(db, Superclass, sc_id)
        if row is None or row.project_id != project.id:
            return jsonify({"error": "Суперкласс не найден."}), 404
        # Классы не удаляются — им проставляется NULL (SET NULL в схеме),
        # то есть они просто выпадают из схлопывания при экспорте.
        freed = db.execute(
            select(func.count()).select_from(LabelClass)
            .where(LabelClass.superclass_id == row.id)
        ).scalar_one()
        db.delete(row)
        db.commit()
        return jsonify({"ok": True, "classes_ungrouped": freed})
    finally:
        db.close()


@bp.get("/api/images/<image_id>/thumb")
def image_thumb(image_id):
    return _serve(image_id, "thumb")


@bp.get("/api/images/<image_id>/preview")
def image_preview(image_id):
    return _serve(image_id, "preview")


@bp.get("/api/images/<image_id>/file")
def image_file(image_id):
    return _serve(image_id, "file")
