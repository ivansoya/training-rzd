"""Маски seg-сети по рамкам (`agent_runner.box_masks`) — те же, что `retina_masks` у ultralytics.

Случайные протомаски с полями входа (кадр 900×700 в квадратном входе): внутри каждой рамки маска
обязана совпасть с `ops.process_mask_native` — их разница и была причиной «лесенки» (AGENT-SEG-MASKRES).
"""
import pytest

torch = pytest.importorskip("torch")
ops = pytest.importorskip("ultralytics.utils.ops")

from training_svc import agent_runner


def test_маска_по_рамке_совпадает_с_маской_кадра_ultralytics():
    gen = torch.Generator().manual_seed(0)
    h, w = 700, 900
    protos = torch.randn(32, 160, 160, generator=gen)          # вход 640×640: кадр ужат в 0,711, поля сверху и снизу
    coefs = torch.randn(6, 32, generator=gen)
    boxes = torch.tensor([[10.3, 20.7, 300.2, 260.9], [0, 0, 900, 700], [450.5, 600.2, 899.9, 699.9],
                          [100, 100, 101.4, 130], [700, 10, 705, 12], [5, 5, 5, 40]])
    ref = ops.process_mask_native(protos, coefs, boxes, (h, w)).numpy()
    got = agent_runner.box_masks(protos, coefs, boxes, (h, w))
    for j, (x0, y0, m) in enumerate(got):
        whole = ref[j]
        assert whole[:, :x0].sum() == whole[:y0].sum() == 0
        assert whole.sum() == whole[y0:y0 + m.shape[0], x0:x0 + m.shape[1]].sum()   # вне рамки маски нет
        if m.size:
            diff = (whole[y0:y0 + m.shape[0], x0:x0 + m.shape[1]] != m).mean()
            assert diff < 1e-3, (j, diff)
    assert got[-1][2].size == 0   # рамка нулевой ширины — пустая вырезка
