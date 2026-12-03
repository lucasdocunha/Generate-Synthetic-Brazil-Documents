"""YAML de execução: define O QUE gerar numa rodada (quantas amostras, mix de
tipos, variantes, degradações, artefatos gravados, exports de treino).

    python -m pipeline.cli generate --config examples/configs/qwen_vl_50k.yaml

Convenções:
- Todo bloco de pesos (`{nome: peso}`) é relativo e normalizado: serve
  `50/30/20` ou `0.5/0.3/0.2`.
- Chave ausente = comportamento anterior do gerador (mesmas seeds, mesmas
  amostras). Chave desconhecida é erro (pega typo em vez de ignorar).
- Em YAML, `run.count` é o TOTAL de amostras, repartido entre `documents` pelos
  pesos (maior resto). Sem `documents`, todos os tipos registrados entram com
  o mesmo peso.

O schema é validado com pydantic; erros trazem o caminho do campo.
"""

from __future__ import annotations

from dataclasses import fields as dc_fields
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from export.qwen import QwenConfig
from pipeline.config import RunConfig
from pipeline.sampling import ARTIFACT_PRESETS, DEFAULT_TILT, SCAN_MODES

PORTAL_VARIANTS = ("classic_fazenda", "modern_svrs")


class ConfigError(ValueError):
    """YAML inválido (mensagem já formatada para o usuário)."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _check_weights(v: dict | None, what: str, allowed=None):
    if v is None:
        return v
    if not v:
        raise ValueError(f"{what}: dicionário de pesos vazio")
    if any(w < 0 for w in v.values()) or sum(v.values()) <= 0:
        raise ValueError(f"{what}: pesos devem ser >= 0 e somar mais que 0")
    if allowed is not None:
        bad = sorted(str(k) for k in v if k not in allowed)
        if bad:
            raise ValueError(f"{what}: valores inválidos {bad}; opções: {sorted(allowed)}")
    return v


class RunSection(_Strict):
    count: int = Field(100, ge=1)  # TOTAL de amostras da rodada
    seed: int = 42
    workers: int = Field(4, ge=1)
    out_dir: str = "dataset"
    splits: dict[str, float] = Field(default_factory=lambda: {"train": 0.8, "val": 0.1, "test": 0.1})

    @field_validator("splits")
    @classmethod
    def _splits(cls, v):
        return _check_weights(v, "run.splits")


class RenderSection(_Strict):
    # lista = uniforme (como hoje); dict = pesos por DPI
    dpi: list[int] | dict[int, float] = Field(default_factory=lambda: [150, 200, 300])
    image_source: Literal["lib_pdf", "html"] = "lib_pdf"

    @field_validator("dpi")
    @classmethod
    def _dpi(cls, v):
        if not v:
            raise ValueError("render.dpi vazio")
        if isinstance(v, dict):
            _check_weights(v, "render.dpi")
        if any(d < 30 for d in (v if isinstance(v, list) else v.keys())):
            raise ValueError("render.dpi: valores < 30 não fazem sentido")
        return v


class DocumentSection(_Strict):
    weight: float = Field(1.0, ge=0)
    cnpj_alnum_ratio: float | None = Field(None, ge=0.0, le=1.0)
    erp_style: dict[str, float] | None = None  # danfe
    profile: dict[str, Any] | None = None  # danfe (campos de NfeProfile)
    portal_variant: dict[str, float] | None = None  # nfe_portal
    city_layout: dict[str, float] | None = None  # nfse_legado


class TiltSection(_Strict):
    probability: float = Field(DEFAULT_TILT["probability"], ge=0.0, le=1.0)
    min_deg: float = Field(DEFAULT_TILT["min_deg"], ge=0.0)
    max_deg: float = Field(DEFAULT_TILT["max_deg"], ge=0.0)

    @model_validator(mode="after")
    def _order(self):
        if self.min_deg > self.max_deg:
            raise ValueError("tilt: min_deg maior que max_deg")
        return self


class AugmentationSection(_Strict):
    enabled: bool = True  # false: sem artefatos, sem inclinação, clean_digital
    artifact_preset: dict[str, float] | None = None
    tilt: TiltSection | None = None
    scan_mode: dict[str, float] | None = None

    @field_validator("artifact_preset")
    @classmethod
    def _presets(cls, v):
        return _check_weights(v, "augmentation.artifact_preset", ARTIFACT_PRESETS)

    @field_validator("scan_mode")
    @classmethod
    def _scan(cls, v):
        return _check_weights(v, "augmentation.scan_mode", SCAN_MODES)


class OutputsSection(_Strict):
    xml: bool = True
    pdf: bool = True
    images: bool = True  # páginas limpas
    images_aug: bool = True  # página 1 degradada (par do label)
    images_geo: bool = True  # variante geométrica (sem boxes válidas)
    labels: bool = True  # labels/<id>.json
    html: bool = False  # html/md (precisa de Chromium: playwright install chromium)


class ExportsSection(_Strict):
    qwen_vl: QwenConfig | None = None


class RunFile(_Strict):
    run: RunSection = Field(default_factory=RunSection)
    render: RenderSection = Field(default_factory=RenderSection)
    documents: dict[str, DocumentSection] = Field(default_factory=dict)
    augmentation: AugmentationSection | None = None
    outputs: OutputsSection = Field(default_factory=OutputsSection)
    exports: ExportsSection = Field(default_factory=ExportsSection)


# --- validações que dependem do registro de tipos / dos geradores -----------------

# variante -> doctypes que a aceitam
_VARIANT_OWNERS = {
    "erp_style": ("danfe",),
    "profile": ("danfe",),
    "portal_variant": ("nfe_portal",),
    "city_layout": ("nfse_legado",),
}


def _validate_documents(documents: dict[str, DocumentSection]) -> list[str]:
    from generator.nfe_profile import CRT_BY_REGIME, WEIGHTS, NfeProfile
    from generator.nfse_legado import CITY_STYLES
    from pipeline.registry import DOCTYPES

    errors = []
    profile_types = {f.name: f.type for f in dc_fields(NfeProfile)}
    erp_styles = set(WEIGHTS["render"]["erp_styles"])
    for dt, doc in documents.items():
        where = f"documents.{dt}"
        if dt not in DOCTYPES:
            errors.append(f"{where}: tipo desconhecido; opções: {sorted(DOCTYPES)}")
            continue
        for key, owners in _VARIANT_OWNERS.items():
            if getattr(doc, key) is not None and dt not in owners:
                errors.append(f"{where}.{key}: só vale para {', '.join(owners)}")
        for key, allowed in (("erp_style", erp_styles), ("portal_variant", PORTAL_VARIANTS),
                             ("city_layout", CITY_STYLES)):
            try:
                _check_weights(getattr(doc, key), f"{where}.{key}", allowed)
            except ValueError as e:
                errors.append(str(e))
        for field, rule in (doc.profile or {}).items():
            fw = f"{where}.profile.{field}"
            if field not in profile_types:
                errors.append(f"{fw}: campo inexistente em NfeProfile; opções: {sorted(profile_types)}")
            elif isinstance(rule, dict):
                try:
                    _check_weights(rule, fw, CRT_BY_REGIME if field == "regime" else None)
                except ValueError as e:
                    errors.append(str(e))
            elif profile_types[field] in (bool, "bool"):
                if isinstance(rule, bool):
                    continue
                if not isinstance(rule, (int, float)) or not 0 <= rule <= 1:
                    errors.append(f"{fw}: use true/false ou uma probabilidade entre 0 e 1")
            else:
                errors.append(f"{fw}: campo não booleano exige pesos categóricos ({{valor: peso}})")
    return errors


def parse_config(data: dict, overrides: dict | None = None) -> RunConfig:
    """dict (já lido do YAML) -> `RunConfig`. `overrides`: `count, seed, workers,
    out_dir, force` vindos de flags do CLI (valem mais que o YAML)."""
    overrides = {k: v for k, v in (overrides or {}).items() if v is not None}
    data = dict(data or {})
    run = dict(data.get("run") or {})
    run.update({k: overrides[k] for k in ("count", "seed", "workers", "out_dir") if k in overrides})
    data["run"] = run
    try:
        raw = RunFile.model_validate(data)
    except ValidationError as e:
        lines = [f"  - {'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()]
        raise ConfigError("YAML inválido:\n" + "\n".join(lines)) from e

    from pipeline.registry import DOCTYPES

    documents = raw.documents or {dt: DocumentSection() for dt in DOCTYPES}
    errors = _validate_documents(documents)
    if sum(d.weight for d in documents.values()) <= 0:
        errors.append("documents: soma dos pesos deve ser maior que 0")
    out = raw.outputs
    qwen = raw.exports.qwen_vl
    qwen_on = bool(qwen and qwen.enabled)
    if not (out.xml or out.pdf or out.images or out.images_aug or out.labels or out.html or qwen_on):
        errors.append("outputs: nada a gravar (todos desligados e sem exports)")
    if errors:
        raise ConfigError("YAML inválido:\n" + "\n".join(f"  - {m}" for m in errors))

    total = sum(raw.run.splits.values())
    dpi = raw.render.dpi
    aug = raw.augmentation.model_dump(exclude_none=True) if raw.augmentation else None
    return RunConfig(
        doctypes=list(documents),
        count=raw.run.count,
        seed=raw.run.seed,
        workers=raw.run.workers,
        out_dir=raw.run.out_dir,
        split_ratios={k: v / total for k, v in raw.run.splits.items()},
        dpi_options=list(dpi) if isinstance(dpi, list) else sorted(dpi),
        dpi_weights=dict(dpi) if isinstance(dpi, dict) else None,
        generate_geometric_variant=out.images_geo,
        html=out.html,
        image_source=raw.render.image_source,
        force=bool(overrides.get("force", False)),
        documents={
            dt: {"weight": d.weight, "variants": d.model_dump(exclude_none=True, exclude={"weight"})}
            for dt, d in documents.items()
        },
        outputs={k: getattr(out, k) for k in ("xml", "pdf", "images", "images_aug", "labels")},
        augmentation=aug,
        qwen=qwen if qwen_on else None,
    )


def load_config(path: str | Path, overrides: dict | None = None) -> RunConfig:
    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf8"))
    except OSError as e:
        raise ConfigError(f"não consegui ler {path}: {e}") from e
    except yaml.YAMLError as e:
        raise ConfigError(f"{path} não é um YAML válido: {e}") from e
    if data is not None and not isinstance(data, dict):
        raise ConfigError(f"{path}: o topo do YAML deve ser um mapa (run:, documents:, ...)")
    return parse_config(data or {}, overrides)


def load_qwen_config(path: str | Path, out_dir: str | None = None) -> tuple[QwenConfig, str]:
    """Só o bloco `exports.qwen_vl` (+ `run.out_dir`), para o comando
    `export-qwen`: reexporta um dataset já gerado, mesmo com `enabled: false`."""
    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf8")) or {}
        raw = RunFile.model_validate(data)
    except (OSError, yaml.YAMLError) as e:
        raise ConfigError(f"não consegui ler {path}: {e}") from e
    except ValidationError as e:
        lines = [f"  - {'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()]
        raise ConfigError("YAML inválido:\n" + "\n".join(lines)) from e
    if raw.exports.qwen_vl is None:
        raise ConfigError(f"{path}: sem bloco exports.qwen_vl")
    return raw.exports.qwen_vl.model_copy(update={"enabled": True}), out_dir or raw.run.out_dir
