"""Auditor de dataset já gerado (PLANO_GERADOR.md secao 4.4): revalida cada
label.json contra o esquema pydantic e confere integridade referencial
(os arquivos de imagem/pdf/xml apontados realmente existem)."""

import json
from pathlib import Path

from pydantic import ValidationError

from validation.schemas import LabelRecord


FISCAL_DOCTYPES = ("danfe", "nfe_portal")


def audit_fiscal(out_dir: Path, doctype: str) -> list:
    """(xml, erro) para cada incoerência fiscal nos XMLs de NF-e do lote."""
    from validation.fiscal_xml import audit_nfe_xml

    errors = []
    for xml_path in sorted((out_dir / doctype / "xml").glob("*/*.xml")):
        for err in audit_nfe_xml(xml_path.read_bytes()):
            errors.append((str(xml_path), err))
    return errors


def audit_doctype(out_dir: Path, doctype: str) -> dict:
    base = out_dir / doctype
    labels_dir = base / "labels"
    results = {
        "total": 0,
        "valid": 0,
        "schema_errors": [],
        "missing_files": [],
        "fiscal_errors": (
            audit_fiscal(out_dir, doctype) if doctype in FISCAL_DOCTYPES else []
        ),
    }

    if not labels_dir.exists():
        return results

    for shard_dir in sorted(labels_dir.iterdir()):
        if not shard_dir.is_dir():
            continue
        for label_path in sorted(shard_dir.glob("*.json")):
            results["total"] += 1
            try:
                data = json.loads(label_path.read_text(encoding="utf8"))
                record = LabelRecord(**data)
            except (json.JSONDecodeError, ValidationError) as e:
                results["schema_errors"].append((str(label_path), str(e)))
                continue

            stem = label_path.stem
            shard = label_path.parent.name
            # `outputs` (YAML) fica no meta: artefato desligado não é "ausente".
            # Sem meta/outputs (dataset legado) confere tudo, como sempre.
            meta_path = base / "metadata" / shard / f"{stem}.meta.json"
            try:
                saved = json.loads(meta_path.read_text(encoding="utf8")).get("outputs") or {}
            except (OSError, json.JSONDecodeError):
                saved = {}

            def _expected(flag):
                return saved.get(flag, True)

            for ref_key, flag in (("xml_path", "xml"), ("pdf_path", "pdf"), ("html_path", None),
                                  ("md_path", None), ("html_visible_path", None)):
                ref = record.source.get(ref_key)
                if ref and (flag is None or _expected(flag)) and not (out_dir / doctype / ref).exists():
                    results["missing_files"].append((str(label_path), ref_key, ref))

            # imagens (limpas por página e degradada)
            for rel, flag in ((f"images/{shard}/{stem}_p1.png", "images"),
                              (f"images_aug/{shard}/{stem}.png", "images_aug")):
                if _expected(flag) and not (out_dir / doctype / rel).exists():
                    results["missing_files"].append((str(label_path), "image", rel))

            if not any(m[0] == str(label_path) for m in results["missing_files"]):
                results["valid"] += 1

    return results


def audit_all(out_dir: Path, doctypes: list) -> dict:
    return {d: audit_doctype(out_dir, d) for d in doctypes}
