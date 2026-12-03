"""Export Qwen-VL: smart_resize, mm -> pixels, filtros, JSONL e ponta a ponta."""

import json
import math
import random
from collections import Counter

import pytest
from PIL import Image

from export.qwen import (
    MissingSourceError,
    QwenConfig,
    build_qwen_record,
    export_qwen_from_dataset,
    fields_for_page,
    merge_qwen,
    smart_resize,
    write_qwen_sample,
)
from pipeline.config import SampleOptions, default_outputs
from pipeline.single import generate_one


def _ref_smart_resize(height, width, factor, min_pixels, max_pixels):
    """Transcrição independente do algoritmo publicado do processor do Qwen2.5-VL
    (round/floor/ceil por fator), para conferir `export.qwen.smart_resize`."""
    def rnd(n):
        return round(n / factor) * factor

    h_bar, w_bar = max(factor, rnd(height)), max(factor, rnd(width))
    if h_bar * w_bar > max_pixels:
        beta = math.sqrt((height * width) / max_pixels)
        h_bar = max(factor, math.floor(height / beta / factor) * factor)
        w_bar = max(factor, math.floor(width / beta / factor) * factor)
    elif h_bar * w_bar < min_pixels:
        beta = math.sqrt(min_pixels / (height * width))
        h_bar = math.ceil(height * beta / factor) * factor
        w_bar = math.ceil(width * beta / factor) * factor
    return h_bar, w_bar


def test_smart_resize_valores_calculados_a_mao():
    assert smart_resize(100, 100, 28, 3136, 10**9) == (112, 112)  # round(3.57)=4
    assert smart_resize(20, 20, 28, 3136, 10**9) == (56, 56)  # abaixo do mínimo: beta=2.8
    assert smart_resize(3000, 3000, 28, 3136, 1_000_000) == (980, 980)  # acima do máximo: beta=3
    assert smart_resize(1188, 840, 28, 3136, 10**9) == (1176, 840)  # 42.43->42 ; 30 exato


def test_smart_resize_bate_com_referencia_e_respeita_invariantes():
    rng = random.Random(1)
    cases = [(3508, 2480), (2339, 1654), (1754, 1241), (297, 210)]
    cases += [(rng.randint(30, 5000), rng.randint(30, 5000)) for _ in range(500)]
    for factor, lo, hi in ((28, 256 * 28**2, 2048 * 28**2), (32, 256 * 32**2, 2048 * 32**2)):
        for h, w in cases:
            got = smart_resize(h, w, factor, lo, hi)
            assert got == _ref_smart_resize(h, w, factor, lo, hi)
            assert got[0] % factor == 0 and got[1] % factor == 0
            assert lo <= got[0] * got[1] <= hi


def test_smart_resize_rejeita_proporcao_absurda():
    with pytest.raises(ValueError):
        smart_resize(10, 5000, 28, 3136, 10**9)


def _label(elements, special=(), pages=1):
    return {
        "pages": [{"page_number": i + 1, "size_mm": {"w": 210.0, "h": 297.0}} for i in range(pages)],
        "elements": elements,
        "layout": {"special_objects": list(special)},
    }


def _el(fids, x, y, w, h, text="X", page=1):
    return {"element_id": "e", "field_ids": fids, "role": "content", "page": page,
            "bbox": {"x": x, "y": y, "w": w, "h": h, "unit": "mm"}, "text": text}


CFG = QwenConfig(min_pixels=3136, max_pixels=10**9)
# folha 210x297 mm em 840x1188 px -> smart_resize = (1176, 840): sx=4, sy=1176/297


def test_mm_para_pixels_da_imagem_redimensionada():
    stats = Counter()
    label = _label([_el(["emit_cnpj_cpf"], 20, 40, 50, 6, "12.345.678/0001-90")])
    items = fields_for_page(label, 1, 840, 1176, CFG, stats)
    # x: 20*4=80 .. 70*4=280 ; y: 40*3.9596=158.4 .. 46*3.9596=182.1
    assert items == [{"label": "emit_cnpj_cpf", "text": "12.345.678/0001-90", "bbox_2d": [80, 158, 280, 182]}]


def test_modo_qwen3_normaliza_em_0_1000():
    cfg = QwenConfig(model="qwen3_vl", min_pixels=3136, max_pixels=10**9)
    assert cfg.factor == 32 and cfg.coord_mode == "norm_1000"
    items = fields_for_page(_label([_el(["a"], 20, 40, 50, 6)]), 1, 840, 1176, cfg, Counter())
    assert items[0]["bbox_2d"] == [95, 135, 333, 155]


def test_defaults_por_modelo():
    q25 = QwenConfig()
    assert (q25.factor, q25.coord_mode, q25.min_pixels, q25.max_pixels) == (28, "abs_pixels", 256 * 784, 2048 * 784)
    q3 = QwenConfig(model="qwen3_vl")
    assert (q3.factor, q3.coord_mode) == (32, "norm_1000")
    with pytest.raises(ValueError):
        QwenConfig(min_pixels=10, max_pixels=5)


def test_caixa_e_cortada_nos_limites_da_imagem():
    stats = Counter()
    items = fields_for_page(_label([_el(["a"], 200, 290, 30, 20)]), 1, 840, 1176, CFG, stats)
    x1, y1, x2, y2 = items[0]["bbox_2d"]
    assert (x2, y2) == (840, 1176) and 0 <= x1 < x2 and 0 <= y1 < y2


def test_filtros_oclusao_tamanho_labels_e_dedupe():
    cfg = QwenConfig(
        min_pixels=3136, max_pixels=10**9, min_box_px=4,
        labels={"include": ["emit_*", "item_*"], "exclude": ["item_*_ncm"], "rename": {"emit_cnpj_cpf": "cnpj_emitente"}},
    )
    stamp = {"type": "stamp", "page": 1, "bbox": {"x": 100, "y": 100, "w": 40, "h": 20, "unit": "mm"}}
    qr = {"type": "qrcode", "page": 1, "bbox": {"x": 20, "y": 40, "w": 50, "h": 6, "unit": "mm"}}  # não é artefato
    els = [
        _el(["emit_cnpj_cpf"], 20, 40, 50, 6, "A"),  # sob qrcode: fica
        _el(["emit_xNome"], 100, 100, 30, 10, "COBERTO"),  # sob carimbo: sai
        _el(["emit_IE"], 20, 60, 0.5, 0.5, "TINY"),  # < 4 px: sai
        _el(["dest_xNome"], 20, 70, 50, 6, "FORA"),  # include não pega
        _el(["item_1_ncm"], 20, 80, 50, 6, "NCM"),  # exclude
        _el(["item_1_codigo", "item_1_descricao"], 20, 90, 50, 6, "DOIS"),  # um span, dois labels
        _el([], 20, 120, 50, 6, "SEM CAMPO"),
    ]
    stats = Counter()
    items = fields_for_page(_label(els, special=[stamp, qr]), 1, 840, 1176, cfg, stats)
    assert [(i["label"], i["text"]) for i in items] == [
        ("cnpj_emitente", "A"), ("item_1_codigo", "DOIS"), ("item_1_descricao", "DOIS"),
    ]
    assert stats["occluded"] == 1 and stats["too_small"] == 1 and stats["filtered"] == 2


def test_ordem_de_leitura_y_depois_x():
    els = [_el(["b"], 100, 50, 20, 6), _el(["a"], 10, 50, 20, 6), _el(["c"], 10, 20, 20, 6)]
    items = fields_for_page(_label(els), 1, 840, 1176, CFG, Counter())
    assert [i["label"] for i in items] == ["c", "a", "b"]


def test_formato_do_registro_jsonl():
    items = [{"label": "emit_xNome", "text": "AÇOUGUE São João", "bbox_2d": [1, 2, 30, 40]}]
    rec = build_qwen_record(items, "images/x.png", CFG)
    assert set(rec) == {"messages", "images"}
    assert rec["images"] == ["images/x.png"]
    user, assistant = rec["messages"]
    assert user == {"role": "user", "content": "<image>Extract the document fields. Return JSON with label, text and bbox_2d."}
    assert assistant["role"] == "assistant"
    assert "AÇOUGUE São João" in assistant["content"]  # sem \u escapes
    assert json.loads(assistant["content"]) == items


def test_escrita_merge_e_pagina_2(tmp_path):
    cfg = QwenConfig(min_pixels=3136, max_pixels=10**9, pages="all", image_format="jpg")
    label = _label([_el(["a"], 20, 40, 50, 6, "P1"), _el(["b"], 20, 40, 50, 6, "P2", page=2)], pages=2)
    imgs = {1: Image.new("RGB", (840, 1188), "white"), 2: Image.new("RGB", (840, 1188), "white")}
    frag = write_qwen_sample(tmp_path, "danfe", 0, "danfe_train_00000000", "train", label, imgs, cfg)
    assert len(frag["records"]) == 2
    assert [r["images"][0] for r in frag["records"]] == [
        "images/danfe/0000/danfe_train_00000000.jpg", "images/danfe/0000/danfe_train_00000000_p2.jpg",
    ]
    # fragmento sem meta.json (amostra que falhou) não entra no JSONL
    assert merge_qwen(tmp_path, cfg)["records"] == {}
    meta = tmp_path / "danfe" / "metadata" / "0000" / "danfe_train_00000000.meta.json"
    meta.parent.mkdir(parents=True)
    meta.write_text("{}")
    info = merge_qwen(tmp_path, cfg)
    assert info["records"] == {"train": 2} and info["fields"] == 2
    lines = (tmp_path / "qwen_vl" / "train.jsonl").read_text().splitlines()
    assert len(lines) == 2
    with Image.open(tmp_path / "qwen_vl" / json.loads(lines[0])["images"][0]) as im:
        assert im.size == (840, 1176)  # redimensionada por smart_resize
    assert json.loads((tmp_path / "qwen_vl" / "dataset_info.json").read_text())["factor"] == 28


def test_ponta_a_ponta_e_reexport(tmp_path):
    cfg = QwenConfig(min_pixels=200704, max_pixels=1605632)
    opts = SampleOptions(outputs=default_outputs(), qwen=cfg)
    for i in range(2):
        assert generate_one("danfe", "train", i, 5, tmp_path, dpi_options=(150,), force=True,
                            generate_geometric_variant=False, sample_opts=opts) is not None
    info = merge_qwen(tmp_path, cfg)
    assert info["records"] == {"train": 2} and info["fields"] > 20

    recs = [json.loads(line) for line in (tmp_path / "qwen_vl" / "train.jsonl").read_text().splitlines()]
    for rec in recs:
        with Image.open(tmp_path / "qwen_vl" / rec["images"][0]) as im:
            w, h = im.size
        assert w % 28 == 0 and h % 28 == 0 and cfg.min_pixels <= w * h <= cfg.max_pixels
        items = json.loads(rec["messages"][1]["content"])
        assert items
        for it in items:
            x1, y1, x2, y2 = it["bbox_2d"]
            assert all(isinstance(v, int) for v in it["bbox_2d"])
            assert 0 <= x1 < x2 <= w and 0 <= y1 < y2 <= h
            assert it["text"] and it["label"]

    # reexport a partir do disco com outros parâmetros reproduz a mesma estrutura
    before = (tmp_path / "qwen_vl" / "train.jsonl").read_text()
    again = export_qwen_from_dataset(tmp_path, cfg, log=lambda *_: None)
    assert again["records"] == {"train": 2}
    assert (tmp_path / "qwen_vl" / "train.jsonl").read_text() == before
    smaller = export_qwen_from_dataset(
        tmp_path, cfg.model_copy(update={"max_pixels": 500_000}), log=lambda *_: None
    )
    assert smaller["max_pixels"] == 500_000
    rec = json.loads((tmp_path / "qwen_vl" / "train.jsonl").read_text().splitlines()[0])
    with Image.open(tmp_path / "qwen_vl" / rec["images"][0]) as im:
        assert im.size[0] * im.size[1] <= 500_000


def test_reexport_sem_fontes_nao_destroi_o_export_existente(tmp_path):
    cfg = QwenConfig(min_pixels=200704, max_pixels=1605632)
    outputs = default_outputs() | {"images_aug": False}
    generate_one("danfe", "train", 0, 5, tmp_path, dpi_options=(150,), force=True,
                 generate_geometric_variant=False, sample_opts=SampleOptions(outputs=outputs, qwen=cfg))
    merge_qwen(tmp_path, cfg)
    before = (tmp_path / "qwen_vl" / "train.jsonl").read_text()
    with pytest.raises(MissingSourceError):
        export_qwen_from_dataset(tmp_path, cfg, log=lambda *_: None)
    assert (tmp_path / "qwen_vl" / "train.jsonl").read_text() == before
