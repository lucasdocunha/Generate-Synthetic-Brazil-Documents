"""YAML de execução: validação, mix por porcentagem, variantes/augmentation por
pesos e gating de artefatos."""

import json
import random
from pathlib import Path

import pytest

from pipeline.batch import run_mix
from pipeline.config import RunConfig, SampleOptions
from pipeline.registry import DOCTYPES
from pipeline.sampling import allocate_counts, cfg_rng, draw_augmentation, draw_variants
from pipeline.single import generate_one
from pipeline.yaml_config import ConfigError, load_config, parse_config

# --- alocação do mix -------------------------------------------------------------

def test_allocate_counts_soma_exata_e_proporcional():
    got = allocate_counts(10, {"a": 70, "b": 30})
    assert got == {"a": 7, "b": 3}
    got = allocate_counts(10, {"a": 1, "b": 1, "c": 1})  # 3.33 cada: o resto vai para a primeira chave
    assert sum(got.values()) == 10 and got == {"a": 4, "b": 3, "c": 3}
    assert allocate_counts(5, {"a": 1, "b": 0}) == {"a": 5, "b": 0}
    assert allocate_counts(0, {"a": 1}) == {"a": 0}
    for total in (1, 7, 99, 50_000):
        w = {"x": 0.55, "y": 0.2, "z": 0.15, "w": 0.1}
        out = allocate_counts(total, w)
        assert sum(out.values()) == total
        assert all(abs(out[k] - total * w[k]) < 1 for k in w)
    with pytest.raises(ValueError):
        allocate_counts(5, {"a": 0})


# --- parse / validação -----------------------------------------------------------

def test_yaml_vazio_usa_todos_os_tipos_e_defaults():
    cfg = parse_config({})
    assert cfg.is_mix and set(cfg.documents) == set(DOCTYPES)
    assert cfg.count == 100 and cfg.split_ratios == {"train": 0.8, "val": 0.1, "test": 0.1}
    assert cfg.outputs == dict.fromkeys(("xml", "pdf", "images", "images_aug", "labels"), True)
    assert cfg.augmentation is None and cfg.qwen is None and cfg.dpi_weights is None


def test_yaml_completo_converte_para_runconfig():
    cfg = parse_config({
        "run": {"count": 50, "seed": 3, "workers": 2, "out_dir": "x", "splits": {"train": 90, "val": 10}},
        "render": {"dpi": {150: 1, 300: 3}},
        "documents": {"danfe": {"weight": 60, "cnpj_alnum_ratio": 0.5, "erp_style": {"galago": 1},
                                "profile": {"dest_pj": 0.7, "regime": {"mei": 1}, "landscape": True}},
                      "nfse_legado": {"weight": 40, "city_layout": {"ginfes": 1}}},
        "augmentation": {"artifact_preset": {"none": 1}, "tilt": {"probability": 0.2}},
        "outputs": {"images_geo": False, "html": True, "pdf": False},
        "exports": {"qwen_vl": {"enabled": True, "model": "qwen3_vl"}},
    })
    assert cfg.doctypes == ["danfe", "nfse_legado"] and cfg.count == 50
    assert cfg.split_ratios == {"train": 0.9, "val": 0.1}  # normalizado
    assert cfg.dpi_weights == {150: 1, 300: 3} and cfg.dpi_options == [150, 300]
    assert cfg.generate_geometric_variant is False and cfg.html is True and cfg.outputs["pdf"] is False
    assert cfg.documents["danfe"]["weight"] == 60
    assert cfg.documents["danfe"]["variants"]["profile"]["landscape"] is True
    assert cfg.augmentation["tilt"] == {"probability": 0.2, "min_deg": 0.7, "max_deg": 3.8}
    assert cfg.qwen.factor == 32


def test_flags_do_cli_sobrescrevem_o_yaml():
    cfg = parse_config({"run": {"count": 50, "seed": 3}}, {"count": 7, "seed": None, "out_dir": "o", "force": True})
    assert (cfg.count, cfg.seed, cfg.out_dir, cfg.force) == (7, 3, "o", True)


@pytest.mark.parametrize("data, trecho", [
    ({"documents": {"cnh": {}}}, "tipo desconhecido"),
    ({"documents": {"dacte": {"erp_style": {"galago": 1}}}}, "só vale para danfe"),
    ({"documents": {"danfe": {"erp_style": {"nao_existe": 1}}}}, "valores inválidos"),
    ({"documents": {"danfe": {"profile": {"campo_x": 0.5}}}}, "inexistente em NfeProfile"),
    ({"documents": {"danfe": {"profile": {"n_items": 3}}}}, "não booleano"),
    ({"documents": {"danfe": {"profile": {"dest_pj": 1.5}}}}, "probabilidade"),
    ({"documents": {"danfe": {"profile": {"regime": {"mensal": 1}}}}}, "valores inválidos"),
    ({"documents": {"danfe": {"weight": 0}, "dacte": {"weight": 0}}}, "soma dos pesos"),
    ({"documents": {"danfe": {"pesso": 1}}}, "pesso"),  # typo: extra=forbid
    ({"augmentation": {"artifact_preset": {"carimbo": 1}}}, "valores inválidos"),
    ({"augmentation": {"scan_mode": {"sepia": 1}}}, "valores inválidos"),
    ({"augmentation": {"tilt": {"min_deg": 5, "max_deg": 1}}}, "min_deg"),
    ({"run": {"count": 0}}, "run.count"),
    ({"run": {"splits": {"train": 0, "val": 0}}}, "run.splits"),
    ({"render": {"dpi": []}}, "render.dpi"),
    ({"outputs": dict.fromkeys(("xml", "pdf", "images", "images_aug", "images_geo", "labels"), False)}, "nada a gravar"),
    ({"exports": {"qwen_vl": {"min_pixels": 10, "max_pixels": 5}}}, "min_pixels"),
    ({"exports": {"qwen_vl": {"model": "llava"}}}, "model"),
])
def test_yaml_invalido_da_mensagem_clara(data, trecho):
    with pytest.raises(ConfigError) as e:
        parse_config(data)
    assert trecho in str(e.value)


def test_load_config_arquivo(tmp_path):
    ok = tmp_path / "ok.yaml"
    ok.write_text("run: {count: 3}\ndocuments: {danfe: {weight: 1}}\n")
    assert load_config(ok).count == 3
    bad = tmp_path / "bad.yaml"
    bad.write_text("run: [1, 2")
    with pytest.raises(ConfigError, match="YAML"):
        load_config(bad)
    lista = tmp_path / "lista.yaml"
    lista.write_text("- a\n- b\n")
    with pytest.raises(ConfigError, match="mapa"):
        load_config(lista)
    with pytest.raises(ConfigError, match="ler"):
        load_config(tmp_path / "nao_existe.yaml")


def test_exemplos_de_yaml_do_repositorio_sao_validos():
    for path in sorted((Path(__file__).resolve().parent.parent / "examples" / "configs").glob("*.yaml")):
        assert load_config(path).count >= 1, path.name


# --- sorteios --------------------------------------------------------------------

def test_draw_variants_respeita_pesos_e_e_deterministico():
    spec = {"erp_style": {"galago": 1, "standard": 0}, "cnpj_alnum_ratio": 0.9,
            "profile": {"dest_pj": 1.0, "cobr": 0.0, "landscape": True, "regime": {"mei": 1}}}
    out = draw_variants(spec, random.Random(0))
    assert out == {"cnpj_alnum_ratio": 0.9, "erp_preset": "galago",
                   "profile_overrides": {"dest_pj": True, "cobr": False, "landscape": True, "regime": "mei"}}
    spec2 = {"erp_style": {"a": 1, "b": 1, "c": 1}}
    assert [draw_variants(spec2, random.Random(i)) for i in range(20)] == \
           [draw_variants(spec2, random.Random(i)) for i in range(20)]
    freq = dict.fromkeys("ab", 0)
    rng = random.Random(1)
    for _ in range(2000):
        freq[draw_variants({"erp_style": {"a": 3, "b": 1}}, rng)["erp_preset"]] += 1
    assert 0.70 < freq["a"] / 2000 < 0.80
    assert draw_variants({}, random.Random(0)) == {}


def test_draw_augmentation():
    assert draw_augmentation(None, random.Random(0)) == {}
    assert draw_augmentation({"enabled": True}, random.Random(0)) == {}  # nada pedido: sorteio interno legado
    off = draw_augmentation({"enabled": False, "artifact_preset": {"stamps_only": 1}}, random.Random(0))
    assert off == {"artifact_preset": "none", "angle_deg": 0.0, "scan_mode": "clean_digital"}
    kw = draw_augmentation({"artifact_preset": {"pos_overlay": 1}, "scan_mode": {"bw_binarized_scan": 1},
                            "tilt": {"probability": 1.0, "min_deg": 1.0, "max_deg": 2.0}}, random.Random(3))
    assert kw["artifact_preset"] == "pos_overlay" and kw["scan_mode"] == "bw_binarized_scan"
    assert 1.0 <= abs(kw["angle_deg"]) <= 2.0
    flat = draw_augmentation({"tilt": {"probability": 0.0}}, random.Random(3))
    assert flat == {"angle_deg": 0.0}


def test_sem_yaml_nada_muda():
    assert RunConfig().sample_options("danfe") is None
    assert cfg_rng(5).random() == cfg_rng(5).random()


# --- gating de artefatos e fluxo por amostra -------------------------------------

def _dirs(tmp_path, doctype="danfe"):
    return {p.name for p in (tmp_path / doctype).iterdir()}


def test_so_labels_pula_pdf_imagens_e_rasterizacao(tmp_path):
    outputs = {"xml": False, "pdf": False, "images": False, "images_aug": False, "labels": True}
    row = generate_one("danfe", "train", 0, 9, tmp_path, generate_geometric_variant=False,
                       force=True, sample_opts=SampleOptions(outputs=outputs))
    assert row is not None and row["n_pages"] >= 1
    assert _dirs(tmp_path) == {"labels", "metadata"}
    label = json.loads(next((tmp_path / "danfe" / "labels").rglob("*.json")).read_text())
    assert label["elements"] and "dpi" not in label  # bboxes limpas, sem degradação
    meta = json.loads(next((tmp_path / "danfe" / "metadata").rglob("*.json")).read_text())
    assert meta["dpi"] is None and meta["augmentation"] is None and meta["outputs"] == outputs


def test_so_pdf(tmp_path):
    outputs = {"xml": False, "pdf": True, "images": False, "images_aug": False, "labels": False}
    generate_one("dacte", "train", 0, 9, tmp_path, generate_geometric_variant=False,
                 force=True, sample_opts=SampleOptions(outputs=outputs))
    assert _dirs(tmp_path, "dacte") == {"pdfs", "metadata"}
    assert next((tmp_path / "dacte" / "pdfs").rglob("*.pdf")).read_bytes().startswith(b"%PDF")


def test_so_imagem_degradada_e_resume_com_labels_desligados(tmp_path):
    outputs = {"xml": False, "pdf": False, "images": False, "images_aug": True, "labels": False}
    opts = SampleOptions(outputs=outputs, dpi_weights={150: 1})
    row = generate_one("danfe", "train", 0, 9, tmp_path, generate_geometric_variant=False, sample_opts=opts)
    assert _dirs(tmp_path) == {"images_aug", "metadata"}
    again = generate_one("danfe", "train", 0, 9, tmp_path, generate_geometric_variant=False, sample_opts=opts)
    assert again == row  # resume lê match_rate/n_pages do meta quando não há label


def test_variantes_e_augmentation_do_yaml_chegam_na_amostra(tmp_path):
    opts = SampleOptions(
        variants={"erp_style": {"galago": 1}, "profile": {"dest_pj": True}},
        augmentation={"artifact_preset": {"none": 1}, "scan_mode": {"clean_digital": 1}, "tilt": {"probability": 0.0}},
    )
    generate_one("danfe", "train", 0, 4, tmp_path, dpi_options=(150,), generate_geometric_variant=False,
                 force=True, sample_opts=opts)
    meta = json.loads(next((tmp_path / "danfe" / "metadata").rglob("*.json")).read_text())
    assert meta["variants"]["erp_preset"] == "galago"
    assert meta["profile"]["erp_style"] == "galago" and meta["profile"]["dest_pj"] is True
    assert meta["augmentation"]["scan_mode"] == "clean_digital" and meta["augmentation"]["angle_deg"] == 0.0
    assert meta["augmentation"]["special_objects_added"] == []


def test_sample_options_legado_nao_altera_a_amostra(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    generate_one("dacte", "train", 0, 11, a, dpi_options=(150,), generate_geometric_variant=False, force=True)
    generate_one("dacte", "train", 0, 11, b, dpi_options=(150,), generate_geometric_variant=False, force=True,
                 sample_opts=SampleOptions(augmentation={"enabled": True}))
    la = json.loads(next((a / "dacte" / "labels").rglob("*.json")).read_text())
    lb = json.loads(next((b / "dacte" / "labels").rglob("*.json")).read_text())
    assert la == lb  # um YAML que não pede nada não desloca nenhum sorteio


# --- mix ponta a ponta -----------------------------------------------------------

def test_run_mix_reparte_total_e_gera_jsonl(tmp_path):
    cfg = parse_config({
        "run": {"count": 6, "seed": 2, "workers": 1, "out_dir": str(tmp_path),
                "splits": {"train": 2, "val": 1}},
        "render": {"dpi": [150]},
        "documents": {"dacte": {"weight": 2}, "damdfe": {"weight": 1}},
        "outputs": {"xml": False, "pdf": False, "images": False, "images_aug": False,
                    "images_geo": False, "labels": False},
        "exports": {"qwen_vl": {"enabled": True, "min_pixels": 200704, "max_pixels": 1605632}},
    })
    logs = []
    rows = run_mix(cfg, log=logs.append)
    assert {dt: len(r) for dt, r in rows.items()} == {"dacte": 4, "damdfe": 2}
    assert logs[0] == "mix: dacte=4, damdfe=2"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["dacte", "damdfe", "qwen_vl"]
    info = json.loads((tmp_path / "qwen_vl" / "dataset_info.json").read_text())
    assert info["samples"] == 6 and sum(info["records"].values()) == 6
    total = sum(len((tmp_path / "qwen_vl" / f"{s}.jsonl").read_text().splitlines()) for s in info["records"])
    assert total == 6

    # resume: rodar de novo não refaz nada e o JSONL fica idêntico
    before = (tmp_path / "qwen_vl" / "train.jsonl").read_text()
    run_mix(cfg, log=lambda *_: None)
    assert (tmp_path / "qwen_vl" / "train.jsonl").read_text() == before


def test_mix_do_yaml_da_base_realista_e_auditor_respeita_outputs(tmp_path):
    root = Path(__file__).resolve().parent.parent / "examples" / "configs"
    cfg = load_config(root / "nfe_realista_50k.yaml")
    weights = {dt: d["weight"] for dt, d in cfg.documents.items()}
    assert allocate_counts(cfg.count, weights) == {"danfe": 47000, "nfe_portal": 3000}
    assert cfg.outputs == {"xml": False, "pdf": False, "images": False, "images_aug": True, "labels": True}
    assert cfg.generate_geometric_variant is False and cfg.qwen is None  # JSONL só via export-qwen
    assert cfg.augmentation["scan_mode"]["clean_digital"] == 5

    from validation.auditor import audit_doctype

    opts = SampleOptions(outputs=cfg.outputs)
    generate_one("danfe", "train", 0, 3, tmp_path, dpi_options=(150,), generate_geometric_variant=False,
                 force=True, sample_opts=opts)
    res = audit_doctype(tmp_path, "danfe")
    assert (res["total"], res["valid"], res["missing_files"]) == (1, 1, [])
    # apagar a imagem que DEVERIA existir continua sendo detectado
    next((tmp_path / "danfe" / "images_aug").rglob("*.png")).unlink()
    assert audit_doctype(tmp_path, "danfe")["missing_files"]
