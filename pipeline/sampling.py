"""Sorteios dirigidos pelo YAML de execução (pipeline/yaml_config.py).

Lógica pura (sem renderer/gerador): recebe os specs já validados como dicts
simples e um `random.Random`. Todo sorteio usa um RNG **separado** do que o
pipeline já tinha (`random.Random(f"{seed}:cfg")`), então uma execução sem YAML
continua produzindo exatamente as mesmas amostras de antes.
"""

from __future__ import annotations

import random

# Presets de artefatos físicos aceitos por augmentation/stamps.py::compose_document_artifacts
ARTIFACT_PRESETS = (
    "none", "stamps_only", "stamp_and_cnpj", "pos_overlay", "signature_and_scratches",
    "all_stamps", "pos_and_stamp", "cnpj_stamp",
)
SCAN_MODES = ("clean_digital", "color_scan", "bw_binarized_scan")
# valores abaixo = constantes hoje fixas em augmentation/ (documentação do default)
DEFAULT_TILT = {"probability": 0.65, "min_deg": 0.7, "max_deg": 3.8}


def cfg_rng(seed: int) -> random.Random:
    return random.Random(f"{seed}:cfg")


def weighted_choice(rng: random.Random, weights: dict):
    keys = list(weights)
    return rng.choices(keys, weights=[weights[k] for k in keys], k=1)[0]


def allocate_counts(total: int, weights: dict[str, float]) -> dict[str, int]:
    """Distribui `total` pelos pesos pelo método do maior resto: soma exatamente
    `total`, é determinístico (empate -> ordem das chaves) e erra no máximo 1
    amostra por tipo."""
    positive = {k: w for k, w in weights.items() if w > 0}
    if total < 0 or not positive:
        raise ValueError("allocate_counts: total >= 0 e ao menos um peso positivo")
    s = sum(positive.values())
    exact = {k: total * w / s for k, w in positive.items()}
    counts = {k: int(v) for k, v in exact.items()}
    left = total - sum(counts.values())
    order = sorted(exact, key=lambda k: (-(exact[k] - counts[k]), list(exact).index(k)))
    for k in order[:left]:
        counts[k] += 1
    return {k: counts.get(k, 0) for k in weights}


def draw_variants(spec: dict, rng: random.Random) -> dict:
    """Variantes do documento -> kwargs de `DoctypeSpec.generate` (`gen_opts`).

    `spec` (todas as chaves opcionais): `cnpj_alnum_ratio`, `erp_style` (pesos ->
    `erp_preset`), `portal_variant` (pesos -> `variant`), `city_layout` (pesos) e
    `profile` (campo de NfeProfile -> bool fixo | probabilidade | pesos
    categóricos -> `profile_overrides`).
    """
    out: dict = {}
    if spec.get("cnpj_alnum_ratio") is not None:
        out["cnpj_alnum_ratio"] = spec["cnpj_alnum_ratio"]
    if spec.get("erp_style"):
        out["erp_preset"] = weighted_choice(rng, spec["erp_style"])
    if spec.get("portal_variant"):
        out["variant"] = weighted_choice(rng, spec["portal_variant"])
    if spec.get("city_layout"):
        out["city_layout"] = weighted_choice(rng, spec["city_layout"])
    if spec.get("profile"):
        overrides = {}
        for key, rule in spec["profile"].items():
            if isinstance(rule, dict):
                overrides[key] = weighted_choice(rng, rule)
            elif isinstance(rule, bool):
                overrides[key] = rule
            else:  # float em [0, 1] = probabilidade de o campo (bool) ligar
                overrides[key] = rng.random() < rule
        out["profile_overrides"] = overrides
    return out


def draw_augmentation(spec: dict | None, rng: random.Random) -> dict:
    """Kwargs para `augment_document`. Chave ausente -> não passa o kwarg e o
    sorteio interno de augmentation/ (defaults de sempre) continua valendo."""
    if spec is None:
        return {}
    if not spec.get("enabled", True):
        return {"artifact_preset": "none", "angle_deg": 0.0, "scan_mode": "clean_digital"}
    kw: dict = {}
    if spec.get("artifact_preset"):
        kw["artifact_preset"] = weighted_choice(rng, spec["artifact_preset"])
    if spec.get("scan_mode"):
        kw["scan_mode"] = weighted_choice(rng, spec["scan_mode"])
    if spec.get("tilt"):
        t = {**DEFAULT_TILT, **spec["tilt"]}
        if rng.random() < t["probability"]:
            sign = -1.0 if rng.random() < 0.5 else 1.0
            kw["angle_deg"] = round(sign * rng.uniform(t["min_deg"], t["max_deg"]), 2)
        else:
            kw["angle_deg"] = 0.0
    return kw
