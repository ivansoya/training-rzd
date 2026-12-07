"""Постоянные группы кадров на отдельной тестовой PostgreSQL.

Главное свойство: прибавка кадров не трогает групп старых. Новый кадр
подсаживается к похожей группе, непохожий открывает свою.
"""
import os
import uuid

import pytest

test_url = os.environ.get("TEST_GROUPS_DATABASE_URL")
if not test_url:
    pytest.skip("Для проверки нужна отдельная TEST_GROUPS_DATABASE_URL", allow_module_level=True)
assert os.environ.get("DATABASE_URL") == test_url

import numpy as np

from common import similarity
from common.db import Base, SessionLocal, engine
from common.models import Dataset, EmbeddingGroup, Image, Project


@pytest.fixture(scope="session", autouse=True)
def schema():
    Base.metadata.create_all(engine)


def scene(rng, base, n):
    """Кадры одного перегона: общий вектор и немного шума."""
    return [base + rng.normal(scale=0.02, size=base.shape) for _ in range(n)]


@pytest.fixture
def project():
    db = SessionLocal()
    proj = Project(name="Группы", code=uuid.uuid4().hex[:20])
    db.add(proj); db.flush()
    ds = Dataset(project_id=proj.id, name="Съёмка", identifier="shot")
    db.add(ds); db.commit()
    yield db, proj, ds
    db.close()


def add_frames(db, proj, ds, vectors):
    images = [Image(project_id=proj.id, dataset_id=ds.id, file_name=f"{uuid.uuid4().hex}.jpg",
                    file_path=f"images/{uuid.uuid4().hex}.jpg") for _ in vectors]
    db.add_all(images); db.commit()
    similarity.save_vectors(db, list(zip([i.id for i in images], vectors)))
    return [i.id for i in images]


def test_прибавка_не_трогает_старых_групп(project):
    db, proj, ds = project
    rng = np.random.default_rng(1)
    bases = [rng.normal(size=384) for _ in range(4)]
    for b in bases:
        b /= np.linalg.norm(b)

    old = add_frames(db, proj, ds, scene(rng, bases[0], 20) + scene(rng, bases[1], 20) + scene(rng, bases[2], 20))
    first = similarity.groups_for(db, proj.id, old)
    assert set(first) == set(old)
    assert similarity.groups_for(db, proj.id, old) == first

    same = add_frames(db, proj, ds, scene(rng, bases[1], 10))
    other = add_frames(db, proj, ds, scene(rng, bases[3], 10))
    second = similarity.groups_for(db, proj.id, old + same + other)

    assert all(second[i] == first[i] for i in old)
    # С того же перегона — в уже открытую группу, причём в группу своего перегона.
    scene1 = {first[i] for i in old[20:40]}
    assert all(second[i] in scene1 for i in same)
    # С нового — в новые группы.
    assert not {second[i] for i in other} & set(first.values())


def test_группы_проекта_не_видны_другому(project):
    db, proj, ds = project
    rng = np.random.default_rng(2)
    base = rng.normal(size=384); base /= np.linalg.norm(base)
    mine = add_frames(db, proj, ds, scene(rng, base, 10))
    similarity.groups_for(db, proj.id, mine)

    alien = Project(name="Чужой", code=uuid.uuid4().hex[:20]); db.add(alien); db.flush()
    alien_ds = Dataset(project_id=alien.id, name="Чужая", identifier="alien"); db.add(alien_ds); db.commit()
    theirs = add_frames(db, alien, alien_ds, scene(rng, base, 10))
    got = similarity.groups_for(db, alien.id, theirs)
    owners = {db.get(EmbeddingGroup, uuid.UUID(g)).project_id for g in got.values()}
    assert owners == {alien.id}
