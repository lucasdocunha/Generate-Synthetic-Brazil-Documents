"""Driver de lote (PLANO_GERADOR.md secao 3.2): paralelismo via joblib,
resume = rodar o mesmo comando de novo (o check de "pronto" já está em
`export.writer.is_sample_done`, chamado dentro de `pipeline.single.generate_one`).
"""

import os
from dataclasses import replace
from pathlib import Path

from joblib import Parallel, delayed

from export.manifest import write_manifest
from pipeline.sampling import allocate_counts
from pipeline.single import generate_one


def _backend() -> str:
    """Backend do joblib. `loky` (padrão) recria os semáforos POSIX em
    /dev/shm a cada worker novo; em clusters onde esse diretório é limpo no meio
    do job isso derruba o lote (FileNotFoundError no _SemLock). `multiprocessing`
    usa fork e herda os semáforos, sem depender desses arquivos."""
    return os.environ.get("GERADOR_JOBLIB_BACKEND", "loky")


def _splits_for_count(count: int, split_ratios: dict):
    items = list(split_ratios.items())
    counts = {}
    remaining = count
    for name, ratio in items[:-1]:
        n = round(count * ratio)
        counts[name] = n
        remaining -= n
    counts[items[-1][0]] = max(remaining, 0)
    return counts


def run_batch(doctype: str, cfg, log=print):
    out_dir = Path(cfg.out_dir)
    split_counts = _splits_for_count(cfg.count, cfg.split_ratios)

    sample_opts = cfg.sample_options(doctype)
    rows = []
    for split, n in split_counts.items():
        if n <= 0:
            continue
        log(f"[{doctype}/{split}] gerando {n} amostras...")
        results = Parallel(n_jobs=cfg.workers, backend=_backend())(
            delayed(generate_one)(
                doctype, split, i, cfg.seed, out_dir, cfg.dpi_options, cfg.generate_geometric_variant,
                gen_opts={"cnpj_alnum_ratio": cfg.cnpj_alnum_ratio},
                html=cfg.html, image_source=cfg.image_source,
                force=cfg.force, sample_opts=sample_opts,
            )
            for i in range(n)
        )
        ok = [r for r in results if r is not None]
        failed = len(results) - len(ok)
        log(f"[{doctype}/{split}] {len(ok)}/{n} ok, {failed} falhas (ver .failed_samples.jsonl)")
        rows.extend(ok)

    write_manifest(out_dir, doctype, rows)
    return rows


def finish_exports(cfg, log=print):
    """Passo único no processo principal, depois de todos os workers: monta os
    JSONL de treino a partir dos fragmentos por amostra (ver export/qwen.py)."""
    if cfg.qwen is None or not cfg.qwen.enabled:
        return None
    from export.qwen import merge_qwen

    info = merge_qwen(Path(cfg.out_dir), cfg.qwen)
    log(f"[qwen_vl] {info['records']} registros, {info['fields']} campos "
        f"({info['model']}, factor {info['factor']}) -> {Path(cfg.out_dir) / 'qwen_vl'}")
    if info["discarded"]:
        log(f"[qwen_vl] descartes: {info['discarded']}")
    return info


def run_batch_all(cfg, log=print):
    all_rows = {}
    for doctype in cfg.doctypes:
        all_rows[doctype] = run_batch(doctype, cfg, log=log)
    finish_exports(cfg, log=log)
    return all_rows


def run_mix(cfg, log=print):
    """Mix por porcentagem: `cfg.count` é o TOTAL, repartido entre os tipos de
    `cfg.documents` pelos pesos (maior resto — soma exata e determinística).
    Cada tipo roda pelo `run_batch` normal: mesmos ids, pastas, seeds e resume."""
    weights = {dt: spec["weight"] for dt, spec in cfg.documents.items()}
    counts = allocate_counts(cfg.count, weights)
    log("mix: " + ", ".join(f"{dt}={n}" for dt, n in counts.items()))
    all_rows = {}
    for doctype, n in counts.items():
        if n > 0:
            all_rows[doctype] = run_batch(doctype, replace(cfg, count=n), log=log)
    finish_exports(cfg, log=log)
    return all_rows
