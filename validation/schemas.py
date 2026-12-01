"""Modelos pydantic de validação (PLANO_GERADOR.md secao 4/15).

Escopo desta rodada: o `LabelRecord` (esquema canônico, uniforme entre os 5
tipos — secao 7) e o `ManifestRow` são validados via pydantic de verdade.
Um `FieldValues` pydantic MODEL por tipo de documento (5 modelos distintos,
um por doctype, dado que os campos diferem bastante entre DANFE/DACTE/etc.)
fica como follow-up explícito — por ora, `validate_field_values` faz
checagens estruturais leves (não substitui os 5 modelos completos, mas
pega os erros mais comuns: dict vazio, XML vazio).
"""

import re
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator


class BBox(BaseModel):
    x: float
    y: float
    w: float
    h: float
    unit: Literal["mm"] = "mm"
    obb_points: Optional[list[list[float]]] = None


class Element(BaseModel):
    element_id: str
    field_ids: list[str] = Field(default_factory=list)
    role: Literal["content", "unlabeled", "label", "decoration"]
    page: int
    bbox: BBox
    text: str


class Page(BaseModel):
    page_number: int
    size_mm: Optional[dict] = None


class ExtractionStats(BaseModel):
    fields_total: int
    fields_matched_to_bbox: int
    match_rate: float


class LabelRecord(BaseModel):
    doc_id: str
    doc_type: Literal["DANFE", "DACTE", "DAMDFE", "DANFSE", "DACCE", "NFE_PORTAL", "NFSE_LEGADO"]
    schema_version: str
    source: dict
    pages: list[Page]
    elements: list[Element]
    layout: dict
    ocr: dict
    kie: dict = {}  # opcional: tipos sem KIE (ex.: NFS-e legada) deixam vazio
    extraction_stats: ExtractionStats

    @field_validator("pages")
    @classmethod
    def _at_least_one_page(cls, v):
        if not v:
            raise ValueError("documento sem nenhuma pagina")
        return v


class ManifestRow(BaseModel):
    doc_id: str
    doctype: str
    split: str
    seed: int
    match_rate: float
    n_pages: int


def validate_field_values(doctype: str, field_values: dict) -> list:
    """Checagem estrutural leve (nao substitui um pydantic model por tipo,
    ver nota no topo do arquivo). Retorna lista de erros (vazia = ok)."""
    errors = []
    if not field_values:
        errors.append(f"{doctype}: field_values vazio")
    for key, value in field_values.items():
        if value is None and key not in _OPTIONAL_NONE_KEYS:
            errors.append(f"{doctype}: campo {key!r} e None")
    if doctype in ("danfe", "nfe_portal"):
        errors.extend(validate_danfe_consistency(field_values))
    elif doctype == "dacte":
        for role in ("emit", "rem", "exped", "receb", "dest"):
            _check_doc(errors, f"{role}.cnpj", field_values.get(role, {}).get("cnpj"), "cnpj", doctype)
        if not ACCESS_KEY_RE.match(field_values.get("chave_acesso", "")):
            errors.append("dacte: chave_acesso inválida")
    elif doctype == "damdfe":
        _check_doc(errors, "emit_cnpj", field_values.get("emit_cnpj"), "cnpj", doctype)
        if not ACCESS_KEY_RE.match(field_values.get("chave_acesso", "")):
            errors.append("damdfe: chave_acesso inválida")
    elif doctype == "danfse":
        _check_doc(errors, "emit_cnpj", field_values.get("emit_cnpj"), "cnpj", doctype)
    elif doctype == "dacce":
        _check_doc(errors, "autor_cnpj", field_values.get("autor_cnpj"), "cnpj", doctype)
        _check_doc(errors, "dest_cnpj", field_values.get("dest_cnpj"), "cnpj", doctype)
        if not ACCESS_KEY_RE.match(field_values.get("chave_nfe", "")):
            errors.append("dacce: chave_nfe inválida")
    return errors


# blocos opcionais da NF-e: None significa "ausente neste perfil", não erro
_OPTIONAL_NONE_KEYS = {"retirada", "entrega", "transp", "protocolo", "nfref"}


# --- Checagens de formato/consistência (NF-e) -------------------------------

# CNPJ (numérico ou alfanumérico, IN RFB 2.229/2024): 12 posições [0-9A-Z] + 2 DVs numéricos
CNPJ_RE = re.compile(r"^[0-9A-Z]{12}[0-9]{2}$")
CPF_RE = re.compile(r"^[0-9]{11}$")
# Chave: cUF(2) AAMM(4) CNPJ(14, pode ter letras) mod(2) serie(3) nNF(9) tpEmis(1) cNF(8) cDV(1)
ACCESS_KEY_RE = re.compile(r"^[0-9]{6}[0-9A-Z]{12}[0-9]{26}$")


def _check_doc(errors, label, doc, doc_type, doctype="danfe"):
    regex = CPF_RE if doc_type == "cpf" else CNPJ_RE
    if not doc or not regex.match(doc):
        errors.append(f"{doctype}: {label} com formato inválido para {doc_type}: {doc!r}")


def validate_danfe_consistency(fv: dict) -> list:
    errors = []
    _check_doc(errors, "emit_cnpj", fv.get("emit_cnpj"), "cnpj")
    if "dest_doc" in fv:
        _check_doc(errors, "dest_doc", fv["dest_doc"], fv.get("dest_doc_type", "cpf"))
    for role in ("retirada", "entrega", "transp"):
        part = fv.get(role)
        if part:
            _check_doc(errors, f"{role}.doc", part["doc"], part["doc_type"])

    chave = fv.get("chave_acesso", "")
    if not ACCESS_KEY_RE.match(chave):
        errors.append(f"danfe: chave de acesso com formato inválido: {chave!r}")
    elif chave[6:20] != fv.get("emit_cnpj"):
        errors.append("danfe: CNPJ embutido na chave difere do emitente")

    t = fv.get("totals")
    if t:
        expected = round(t["vProd"] - t["vDesc"] + t["vST"] + t["vFrete"] + t["vSeg"]
                         + t["vOutro"] + t["vIPI"] + t.get("vServ", 0.0), 2)
        if abs(expected - t["vNF"]) > 0.011:
            errors.append(f"danfe: vNF {t['vNF']} != fórmula {expected}")
    cobr = fv.get("cobr")
    if cobr and cobr["dups"]:
        s = round(sum(float(d["vDup"]) for d in cobr["dups"]), 2)
        if abs(s - fv["total_vNF"]) > 0.011:
            errors.append(f"danfe: soma das duplicatas {s} != vNF {fv['total_vNF']}")
    errors.extend(validate_nfe_fiscal(fv))
    return errors


def validate_nfe_fiscal(fv: dict) -> list:
    """Coerência fiscal dos itens contra as tabelas de generator/data/:
    NCM vigente, CEST do NCM, CFOP x âmbito x operação, CST/CSOSN x regime
    e x matriz do CFOP, classe de ST do CST x CFOP."""
    from generator import fiscal_catalog, fiscal_rules

    errors = []
    profile = fv.get("_profile") or {}
    regime = profile.get("regime")
    operation = fv.get("operacao")
    if not regime or not operation:
        return errors  # field_values de versão anterior: sem dados para checar
    interstate = fv["dest_endereco"]["uf"] != fv["emit_endereco"]["uf"]
    leaves = set(fiscal_catalog.ncm_leaves())
    cests = fiscal_catalog.cest_by_ncm()
    cfops = fiscal_rules.cfop_table()
    entrada = fiscal_rules.tp_nf(operation) == "0"
    if entrada:
        expected_scope = "2" if interstate else "1"
    else:
        expected_scope = "6" if interstate else "5"
    is_sale = operation in fiscal_rules.SALE_OPERATIONS
    pf_interstate = fv.get("dest_doc_type") == "cpf" and interstate

    has_nfref = bool((fv.get("nfref") or {}).get("refNFe"))
    if operation in fiscal_rules.DEVOLUCOES and not has_nfref:
        errors.append("danfe: devolução sem NFref")
    if operation == "transferencia" and fv["dest_doc"][:8] != fv["emit_cnpj"][:8]:
        errors.append("danfe: transferência para outra raiz de CNPJ")
    if pf_interstate and not is_sale:
        errors.append(f"danfe: {operation} interestadual para pessoa física")
    if not is_sale and (fv.get("cobr") or {}).get("dups"):
        errors.append(f"danfe: duplicatas em documento de {operation}")

    for idx, it in enumerate(fv.get("items", []), start=1):
        p = f"danfe: item {idx}"
        cfop, cst, ncm = it["CFOP"], it.get("CST", ""), it["NCM"]
        row = cfops.get(cfop)
        if row is None:
            errors.append(f"{p}: CFOP {cfop} fora da tabela")
            continue
        if cfop[0] != expected_scope:
            errors.append(
                f"{p}: CFOP {cfop} não bate com idDest (interestadual={interstate})"
            )
        if it["kind"] == "service":
            if row["grupo"] != "5933" or ncm != "00":
                errors.append(f"{p}: serviço com CFOP {cfop} ou NCM {ncm}")
            continue
        if row["operacao"] not in (operation, "servico") and not (
            row["grupo"] == "5656" and operation == "venda_terceiros"
        ):
            errors.append(
                f"{p}: CFOP {cfop} ({row['operacao']}) em documento de {operation}"
            )
        if ncm not in leaves:
            errors.append(f"{p}: NCM {ncm} não existe na NCM vigente")
            continue  # sem NCM válido não há TIPI/CEST para conferir
        if it.get("CEST") and it["CEST"] not in cests.get(ncm, ()):
            errors.append(f"{p}: CEST {it['CEST']} não alcança o NCM {ncm}")
        monofasico = cst in fiscal_rules.MONOFASICO_CSTS  # vale para todo regime
        if not monofasico and (len(cst) == 3) != (regime != "normal"):
            label = "CSOSN" if len(cst) == 3 else "CST"
            errors.append(f"{p}: {label} {cst} no regime {regime}")
        if pf_interstate:
            if cfop not in ("6107", "6108", "6656"):
                errors.append(f"{p}: venda interestadual a PF com CFOP {cfop}")
            has_base = float(it.get("vBC", "0") or 0) > 0
            if regime == "normal" and has_base and not it.get("_difal"):
                errors.append(f"{p}: venda interestadual a PF sem partilha (DIFAL)")
            if regime != "normal" and it.get("_difal"):
                errors.append(f"{p}: DIFAL destacado por optante do Simples")
        if cst not in fiscal_rules.allowed_csts(row["grupo"], regime):
            errors.append(
                f"{p}: CST/CSOSN {cst} não permitido no CFOP {cfop} ({regime})"
            )
        st_class = fiscal_rules.CST_ST_CLASS.get(cst, "sem")
        if st_class != "sem" and not it.get("CEST"):
            errors.append(f"{p}: CST {cst} com ST/monofásico em NCM {ncm} sem CEST")

        # IPI: só industrial no regime normal, CST conforme a TIPI
        ipi = fiscal_rules.ipi_for(regime, operation, it["kind"], ncm)
        if "_cst_ipi" in it and it["_cst_ipi"] != (ipi[0] if ipi else ""):
            errors.append(
                f"{p}: CST de IPI {it['_cst_ipi']!r} difere da TIPI/operação ({ipi})"
            )
        if not ipi and float(it.get("vIPI", "0") or 0) > 0:
            errors.append(
                f"{p}: IPI destacado sem ser venda de produção no regime normal"
            )

    for idx, it in enumerate(fv.get("items", []), start=1):
        if "_cst_pis_cofins" not in it:
            continue
        expected = {
            fiscal_rules.pis_cofins_for(regime, operation, it["kind"], it["NCM"], c)[0]
            for c in (True, False)
        }
        if it["_cst_pis_cofins"] not in expected:
            errors.append(
                f"danfe: item {idx}: CST de PIS/COFINS {it['_cst_pis_cofins']} "
                f"(esperado {sorted(expected)})"
            )
    return errors
