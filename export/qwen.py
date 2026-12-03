"""Export para fine-tuning de Qwen-VL (JSONL de conversa com `bbox_2d`).

Formato de cada linha (uma por página exportada):

    {"messages": [
        {"role": "user", "content": "<image>Extract the document fields. ..."},
        {"role": "assistant", "content": "[{\\"label\\": \\"emit_cnpj_cpf\\", \\"text\\": \\"...\\",
                                           \\"bbox_2d\\": [x1, y1, x2, y2]}]"}],
     "images": ["images/danfe/0000/danfe_train_00000000.png"]}

Os bboxes ficam em **pixels da imagem redimensionada** por `smart_resize`
(lados múltiplos de `factor`, dentro de `min_pixels`/`max_pixels`) e a imagem
gravada já é essa versão redimensionada: coordenada e imagem batem exatamente
e o processor do Qwen não reescala. Nunca se usa a coordenada da imagem
original. Para Qwen3-VL (`coord_mode = norm_1000`) as coordenadas saem
normalizadas em 0-1000.

Layout em disco (dentro de `<out>/qwen_vl/`):
  images/<doctype>/<shard>/<id>[_pN].<ext>   imagem já redimensionada
  records/<doctype>/<shard>/<id>.json        fragmento por amostra (escrito pelo worker)
  train.jsonl / val.jsonl / test.jsonl       `merge_qwen` concatena os fragmentos
  dataset_info.json                          parâmetros do export + contagens

Os workers só escrevem fragmentos próprios (atômicos); o JSONL é montado uma
vez no processo principal, em ordem determinística — mesmo padrão do
manifesto Parquet (export/manifest.py).
"""

from __future__ import annotations

import fnmatch
import json
import math
import os
from collections import Counter
from pathlib import Path
from typing import Literal

from PIL import Image
from pydantic import BaseModel, Field, model_validator

from export.sharding import shard_dir
from export.writer import _atomic_write_text

# Reaproveita a regra de oclusão do htmlgen (carimbo/POS/assinatura cobrindo o texto).
from htmlgen.occlusion import ARTIFACT_TYPES, _covered_ratio

QWEN_MODELS = {
    # patch 14 x merge 2 = 28; coordenadas absolutas na imagem redimensionada
    "qwen2_5_vl": {"factor": 28, "coord_mode": "abs_pixels"},
    # patch 16 x merge 2 = 32; coordenadas normalizadas em 0-1000
    "qwen3_vl": {"factor": 32, "coord_mode": "norm_1000"},
}
DEFAULT_PROMPT = "Extract the document fields. Return JSON with label, text and bbox_2d."
QWEN_DIRNAME = "qwen_vl"
SPLIT_NAMES = ("train", "val", "test")


class QwenLabelsConfig(BaseModel):
    """Quais campos entram no alvo e com que nome."""

    include: list[str] = Field(default_factory=lambda: ["*"])  # globs sobre o field_id
    exclude: list[str] = Field(default_factory=list)
    rename: dict[str, str] = Field(default_factory=dict)  # field_id -> label


class QwenConfig(BaseModel):
    enabled: bool = False
    model: Literal["qwen2_5_vl", "qwen3_vl"] = "qwen2_5_vl"
    factor: int | None = None  # None -> do modelo
    coord_mode: Literal["abs_pixels", "norm_1000"] | None = None  # None -> do modelo
    min_pixels: int | None = None  # None -> 256 * factor^2
    max_pixels: int | None = None  # None -> 2048 * factor^2
    prompt: str = DEFAULT_PROMPT
    labels: QwenLabelsConfig = Field(default_factory=QwenLabelsConfig)
    occlusion_threshold: float = Field(0.5, ge=0.0, le=1.0)  # 1.0 desliga o descarte por oclusão
    min_box_px: float = Field(4.0, ge=0.0)  # menor lado aceito, em px da imagem redimensionada
    image_format: Literal["png", "jpg"] = "png"
    jpg_quality: int = Field(92, ge=1, le=100)
    pages: Literal["first", "all"] = "first"  # all: páginas >= 2 usam a imagem limpa

    @model_validator(mode="after")
    def _resolve_defaults(self):
        base = QWEN_MODELS[self.model]
        self.factor = self.factor or base["factor"]
        self.coord_mode = self.coord_mode or base["coord_mode"]
        self.min_pixels = self.min_pixels or 256 * self.factor**2
        self.max_pixels = self.max_pixels or 2048 * self.factor**2
        if self.min_pixels > self.max_pixels:
            raise ValueError("qwen_vl: min_pixels maior que max_pixels")
        return self


# --- smart_resize (mesma lógica do qwen_vl_utils / transformers) ------------------

def smart_resize(height: int, width: int, factor: int, min_pixels: int, max_pixels: int) -> tuple[int, int]:
    """Retorna `(h, w)`: múltiplos de `factor`, área em `[min_pixels, max_pixels]`,
    mantendo a proporção o mais próximo possível. Idêntico ao `smart_resize` do
    processor do Qwen2.5-VL (inclusive o `round` bancário do Python)."""
    if max(height, width) / min(height, width) > 200:
        raise ValueError(f"proporção absoluta acima de 200: {width}x{height}")
    h_bar = max(factor, round(height / factor) * factor)
    w_bar = max(factor, round(width / factor) * factor)
    if h_bar * w_bar > max_pixels:
        beta = math.sqrt((height * width) / max_pixels)
        h_bar = max(factor, math.floor(height / beta / factor) * factor)
        w_bar = max(factor, math.floor(width / beta / factor) * factor)
    elif h_bar * w_bar < min_pixels:
        beta = math.sqrt(min_pixels / (height * width))
        h_bar = math.ceil(height * beta / factor) * factor
        w_bar = math.ceil(width * beta / factor) * factor
    return h_bar, w_bar


# --- conversão do label -> alvo do assistant --------------------------------------

def _field_label(field_id: str, labels: QwenLabelsConfig) -> str | None:
    if not any(fnmatch.fnmatchcase(field_id, p) for p in labels.include):
        return None
    if any(fnmatch.fnmatchcase(field_id, p) for p in labels.exclude):
        return None
    return labels.rename.get(field_id, field_id)


def fields_for_page(label: dict, page: int, new_w: int, new_h: int, cfg: QwenConfig, stats: Counter) -> list[dict]:
    """Itens `{label, text, bbox_2d}` de uma página, em ordem de leitura.

    `label` é o label salvo da amostra: para a página 1 ele já foi reprojetado
    pela augmentation (corresponde a `images_aug`); `bbox` em mm, origem no
    topo-esquerdo, e `pages[i].size_mm` dá a folha que o bbox mede.
    """
    size = label["pages"][page - 1]["size_mm"]
    sx, sy = new_w / size["w"], new_h / size["h"]
    arts = []
    if page == 1:
        arts = [o for o in label.get("layout", {}).get("special_objects", []) if o.get("type") in ARTIFACT_TYPES]

    rows = []
    for el in label.get("elements", []):
        if el.get("page", 1) != page or not el.get("field_ids"):
            continue
        text = (el.get("text") or "").strip()
        if not text:
            continue
        if arts and _covered_ratio(el["bbox"], arts) >= cfg.occlusion_threshold:
            stats["occluded"] += len(el["field_ids"])
            continue
        b = el["bbox"]
        x1, y1 = max(0.0, b["x"] * sx), max(0.0, b["y"] * sy)
        x2, y2 = min(float(new_w), (b["x"] + b["w"]) * sx), min(float(new_h), (b["y"] + b["h"]) * sy)
        if x2 - x1 < cfg.min_box_px or y2 - y1 < cfg.min_box_px:
            stats["too_small"] += len(el["field_ids"])
            continue
        if cfg.coord_mode == "norm_1000":
            box = [round(x1 / new_w * 1000), round(y1 / new_h * 1000),
                   round(x2 / new_w * 1000), round(y2 / new_h * 1000)]
        else:
            box = [round(x1), round(y1), round(x2), round(y2)]
        for fid in el["field_ids"]:
            name = _field_label(fid, cfg.labels)
            if name is None:
                stats["filtered"] += 1
                continue
            rows.append((y1, x1, {"label": name, "text": text, "bbox_2d": box}))

    rows.sort(key=lambda r: (r[0], r[1]))
    items, seen = [], set()
    for _, _, item in rows:
        key = (item["label"], tuple(item["bbox_2d"]))
        if key not in seen:  # um span com o mesmo label duas vezes não duplica a linha
            seen.add(key)
            items.append(item)
    return items


def build_qwen_record(items: list[dict], image_rel: str, cfg: QwenConfig) -> dict:
    return {
        "messages": [
            {"role": "user", "content": "<image>" + cfg.prompt},
            {"role": "assistant", "content": json.dumps(items, ensure_ascii=False)},
        ],
        "images": [image_rel],
    }


# --- escrita por amostra ----------------------------------------------------------

def qwen_dir(out_dir: Path) -> Path:
    return Path(out_dir) / QWEN_DIRNAME


def _save_image(img: Image.Image, path: Path, cfg: QwenConfig):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    if cfg.image_format == "jpg":
        img.convert("RGB").save(tmp, format="JPEG", quality=cfg.jpg_quality)
    else:
        img.save(tmp, format="PNG")
    os.replace(tmp, path)


def fragment_path(out_dir: Path, doctype: str, index: int, sid: str) -> Path:
    return qwen_dir(out_dir) / "records" / doctype / shard_dir(index) / f"{sid}.json"


def write_qwen_sample(
    out_dir: Path,
    doctype: str,
    index: int,
    sid: str,
    split: str,
    label: dict,
    page_images: dict[int, Image.Image],
    cfg: QwenConfig,
) -> dict:
    """Grava as imagens redimensionadas e o fragmento da amostra.

    `page_images`: `{página: imagem}` — a página 1 deve ser a degradada
    (`images_aug`), as demais a versão limpa. Retorna o fragmento (com `stats`).
    """
    stats: Counter = Counter()
    pages = [1] if cfg.pages == "first" else sorted(page_images)
    records = []
    for page in pages:
        img = page_images[page]
        new_h, new_w = smart_resize(img.height, img.width, cfg.factor, cfg.min_pixels, cfg.max_pixels)
        items = fields_for_page(label, page, new_w, new_h, cfg, stats)
        if not items:
            stats["pages_without_fields"] += 1
            continue
        if (new_w, new_h) != img.size:
            img = img.resize((new_w, new_h), Image.LANCZOS)
        name = f"{sid}.{cfg.image_format}" if page == 1 else f"{sid}_p{page}.{cfg.image_format}"
        rel = f"images/{doctype}/{shard_dir(index)}/{name}"
        _save_image(img, qwen_dir(out_dir) / rel, cfg)
        records.append(build_qwen_record(items, rel, cfg))
        stats["fields"] += len(items)
    fragment = {"split": split, "records": records, "stats": dict(stats)}
    path = fragment_path(out_dir, doctype, index, sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(path, json.dumps(fragment, ensure_ascii=False))
    return fragment


# --- fusão em JSONL por split -----------------------------------------------------

def merge_qwen(out_dir: Path, cfg: QwenConfig) -> dict:
    """Concatena os fragmentos em `<split>.jsonl` (ordem = caminho do fragmento,
    determinística) e escreve `dataset_info.json`. Retorna o resumo."""
    root = qwen_dir(out_dir)
    lines: dict[str, list[str]] = {}
    totals: Counter = Counter()
    n_samples = 0
    for frag_path in sorted((root / "records").glob("*/*/*.json")):
        doctype, shard = frag_path.parent.parent.name, frag_path.parent.name
        meta = Path(out_dir) / doctype / "metadata" / shard / f"{frag_path.stem}.meta.json"
        if not meta.exists():  # amostra que falhou depois do fragmento: não entra no treino
            continue
        frag = json.loads(frag_path.read_text(encoding="utf8"))
        n_samples += 1
        totals.update(frag["stats"])
        for rec in frag["records"]:
            lines.setdefault(frag["split"], []).append(json.dumps(rec, ensure_ascii=False))
    for split in {*SPLIT_NAMES, *lines}:
        path = root / f"{split}.jsonl"
        if split in lines:
            _atomic_write_text(path, "\n".join(lines[split]) + "\n")
        elif path.exists():
            path.unlink()  # split que deixou de existir (reexport com outros splits)
    info = {
        "format": "qwen_vl_conversation_jsonl",
        "model": cfg.model,
        "factor": cfg.factor,
        "coord_mode": cfg.coord_mode,
        "min_pixels": cfg.min_pixels,
        "max_pixels": cfg.max_pixels,
        "prompt": cfg.prompt,
        "image_format": cfg.image_format,
        "pages": cfg.pages,
        "occlusion_threshold": cfg.occlusion_threshold,
        "min_box_px": cfg.min_box_px,
        "labels": cfg.labels.model_dump(),
        "samples": n_samples,
        "records": {s: len(v) for s, v in sorted(lines.items())},
        "fields": totals.get("fields", 0),
        "discarded": {k: v for k, v in sorted(totals.items()) if k != "fields"},
    }
    _atomic_write_text(root / "dataset_info.json", json.dumps(info, ensure_ascii=False, indent=2))
    return info


# --- reexport a partir de um dataset já gerado -----------------------------------

class MissingSourceError(RuntimeError):
    """Dataset sem `labels/` ou `images_aug/` para reconstruir o export."""


def export_qwen_from_dataset(out_dir: Path, cfg: QwenConfig, doctypes: list[str] | None = None, log=print) -> dict:
    """Reconstrói o JSONL lendo `labels/*.json` + `images_aug/*.png` (e
    `images/*_pN.png` com `pages: all`). Útil para trocar min/max_pixels,
    prompt, labels ou modelo sem regenerar as amostras.

    Tudo-ou-nada: antes de tocar em qualquer arquivo confere que TODAS as
    amostras têm as fontes em disco; se faltar alguma, levanta
    `MissingSourceError` e o export existente fica intacto."""
    out_dir = Path(out_dir)
    root = qwen_dir(out_dir)
    names = doctypes or sorted(
        p.name for p in out_dir.iterdir() if p.is_dir() and (p / "metadata").is_dir()
    )
    todo, missing = [], []
    for doctype in names:
        base = out_dir / doctype
        for meta_path in sorted((base / "metadata").glob("*/*.meta.json")):
            shard, sid = meta_path.parent.name, meta_path.name[: -len(".meta.json")]
            label_path = base / "labels" / shard / f"{sid}.json"
            aug_path = base / "images_aug" / shard / f"{sid}.png"
            if label_path.exists() and aug_path.exists():
                todo.append((doctype, base, shard, sid, meta_path, label_path, aug_path))
            else:
                missing.append(sid)
    if missing or not todo:
        raise MissingSourceError(
            f"{len(missing)} de {len(missing) + len(todo)} amostras sem labels/ ou images_aug/ em {out_dir} "
            "(gere com outputs.labels e outputs.images_aug ligados); nada foi alterado"
            if missing else f"nenhuma amostra pronta em {out_dir}"
        )

    # fontes ok: refaz tudo (fragmentos/imagens antigos podem ter outros parâmetros)
    for old in (root / "records").glob("*/*/*.json"):
        old.unlink()
    for old in (root / "images").glob("*/*/*"):
        old.unlink()
    for doctype, base, shard, sid, meta_path, label_path, aug_path in todo:
        meta = json.loads(meta_path.read_text(encoding="utf8"))
        label = json.loads(label_path.read_text(encoding="utf8"))
        with Image.open(aug_path) as im:
            images = {1: im.convert("RGB")}
        if cfg.pages == "all":
            for n in range(2, len(label["pages"]) + 1):
                p = base / "images" / shard / f"{sid}_p{n}.png"
                if p.exists():
                    with Image.open(p) as im:
                        images[n] = im.convert("RGB")
        write_qwen_sample(out_dir, doctype, meta["index"], sid, meta["split"], label, images, cfg)
    log(f"{len(todo)} amostras reexportadas")
    return merge_qwen(out_dir, cfg)
