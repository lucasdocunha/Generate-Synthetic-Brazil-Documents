"""Gera as tabelas fiscais versionadas em generator/data/ a partir de fontes oficiais.

Uso:
    python tools/build_fiscal_tables.py              # baixa as três fontes
    python tools/build_fiscal_tables.py --ncm-json ncm.json --tipi-docx tipi.docx \\
        --cest-html cv142.html                       # usa cópias locais

Fontes:
    NCM   Siscomex, nomenclatura vigente (JSON público).
    TIPI  Receita Federal, TIPI consolidada (.docx; Decreto 11.158/2022 e
          atualizações listadas no próprio arquivo).
    CEST  Confaz, Convênio ICMS 142/2018 (HTML consolidado com os anexos).

Saídas (generator/data/):
    ncm.csv       todos os nós da NCM (capítulo, posição, subposições e itens):
                  codigo (só dígitos, 2 a 8) e descricao (sem HTML e sem os
                  hífens de nível). A descrição completa de um NCM de 8 dígitos
                  é composta em tempo de carga por `generator.fiscal_catalog`.
    tipi.csv      ncm (8 dígitos) e aliquota_ipi ("NT" ou percentual).
    cest.csv      cest, segmento e descricao de cada CEST vigente.
    cest_ncm.csv  ncm (8 dígitos) e cest: para cada NCM, os CESTs cujo NCM/SH
                  do Convênio é o prefixo mais específico que o alcança.

Regras de limpeza do Convênio 142/2018 (ver `parse_cest`):
- só os Anexos II a XXV (segmentos de ST). O Anexo XXVI (venda porta a porta)
  cita capítulos inteiros e vale só para marketing direto; o XXVII é a lista
  de mercadorias NÃO sujeitas a ST; o I e o XXVIII+ não são listas de itens;
- linhas de redação anterior (classe CSS "...verde" no site do Confaz) e itens
  "REVOGADO" são descartados;
- NCM/SH do Convênio que não existe mais na NCM vigente (códigos desdobrados
  depois da publicação) é truncado para a subposição (6 dígitos) e, se ainda
  não houver correspondência, para a posição (4 dígitos).

Estar num anexo do Convênio torna o NCM elegível a substituição tributária;
se a ST se aplica de fato depende da legislação de cada UF.
"""

import argparse
import csv
import io
import json
import re
import urllib.request
import zipfile
from collections import defaultdict
from pathlib import Path

from lxml import etree, html

NCM_URL = (
    "https://portalunico.siscomex.gov.br/classif/api/publico/"
    "nomenclatura/download/json?perfil=PUBLICO"
)
TIPI_URL = (
    "https://www.gov.br/receitafederal/pt-br/acesso-a-informacao/legislacao/"
    "documentos-e-arquivos/tipi.docx/@@download/file"
)
CEST_URL = "https://www.confaz.fazenda.gov.br/legislacao/convenios/2018/CV142_18"

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "generator" / "data"

_TAG_RE = re.compile(r"<[^>]+>")
_LEADING_DASHES_RE = re.compile(r"^[\s\-–]+")
_SPACES_RE = re.compile(r"\s+")
_NCM8_RE = re.compile(r"\d{4}\.\d{2}\.\d{2}")
_CEST_RE = re.compile(r"\d{2}\.\d{3}\.\d{2}")
_ANNEX_RE = re.compile(r"ANEXO ([IVXL]+)")

_ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50}
# Anexos do Convênio 142/2018 que são listas de mercadorias sujeitas a ST.
CEST_ST_ANNEXES = range(2, 26)  # II a XXV


def roman_to_int(s: str) -> int:
    total = 0
    for a, b in zip(s, s[1:] + " ", strict=False):
        v = _ROMAN[a]
        total += -v if b != " " and _ROMAN[b] > v else v
    return total


def clean_text(text: str) -> str:
    text = _TAG_RE.sub("", text)
    return _SPACES_RE.sub(" ", text).strip()


def clean_description(desc: str) -> str:
    desc = _LEADING_DASHES_RE.sub("", clean_text(desc))
    return desc.rstrip(".:;").strip()


# --------------------------------------------------------------------------
# NCM
# --------------------------------------------------------------------------


def parse_ncm(raw: dict) -> list[dict]:
    rows = [
        {
            "codigo": n["Codigo"].replace(".", ""),
            "descricao": clean_description(n["Descricao"]),
        }
        for n in raw["Nomenclaturas"]
    ]
    rows.sort(key=lambda r: r["codigo"])
    return rows


# --------------------------------------------------------------------------
# TIPI
# --------------------------------------------------------------------------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def parse_tipi(docx_bytes: bytes) -> tuple[list[dict], list[str]]:
    """Linhas (ncm, aliquota_ipi) e a lista de atos de atualização do arquivo."""
    with zipfile.ZipFile(io.BytesIO(docx_bytes)) as z:
        doc = etree.fromstring(z.read("word/document.xml"))
    body = doc.find(f"{_W}body")

    paras = [
        "".join(t.text or "" for t in p.iter(f"{_W}t")).strip()
        for p in body.findall(f"{_W}p")
    ]
    updates = []
    if "Atualizações:" in paras:
        for p in paras[paras.index("Atualizações:") + 1 :]:
            if not p:
                continue
            if not re.match(r"^(Decreto|Ato|Lei|Instru|Resolu|Portaria)", p):
                break
            updates.append(p)

    rates = {}
    for tr in body.iter(f"{_W}tr"):
        cells = [
            "".join(t.text or "" for t in tc.iter(f"{_W}t")).strip()
            for tc in tr.findall(f"{_W}tc")
        ]
        if len(cells) != 3 or not _NCM8_RE.fullmatch(cells[0]):
            continue  # cabeçalhos, nós intermediários e linhas "Ex"
        aliq = cells[2].upper()
        if aliq != "NT":
            aliq = f"{float(aliq.replace(',', '.')):g}"
        rates.setdefault(cells[0].replace(".", ""), aliq)
    rows = [{"ncm": k, "aliquota_ipi": v} for k, v in sorted(rates.items())]
    return rows, updates


# --------------------------------------------------------------------------
# CEST
# --------------------------------------------------------------------------


def _cest_rows(page_html: bytes):
    """(anexo, cest, tokens NCM/SH, descrição) das linhas vigentes."""
    tree = html.fromstring(page_html)
    annex = 0
    for el in tree.iter("p", "tr"):
        if el.tag == "p":
            m = _ANNEX_RE.fullmatch(clean_text(el.text_content()))
            if m:
                annex = roman_to_int(m.group(1))
            continue
        cells = [clean_text(td.text_content()) for td in el.findall("td")]
        idx = next((i for i, c in enumerate(cells) if _CEST_RE.fullmatch(c)), None)
        if idx is None or idx + 2 >= len(cells):
            continue
        classes = {p.get("class") or "" for p in el.iter("p")}
        if any("verde" in c for c in classes):
            continue  # redação anterior
        desc = cells[idx + 2]
        if desc.upper().startswith("REVOGAD"):
            continue
        yield annex, cells[idx], cells[idx + 1].split(), desc


def parse_cest(page_html: bytes, ncm_leaves: set[str]):
    """Retorna (cest_rows, cest_ncm_rows, stats)."""
    by_prefix: dict[str, set[str]] = defaultdict(set)
    for leaf in ncm_leaves:
        for size in (2, 4, 5, 6, 7, 8):
            by_prefix[leaf[:size]].add(leaf)

    cests: dict[str, dict] = {}
    # ncm -> (tamanho do prefixo mais específico, {cest})
    best: dict[str, tuple[int, set[str]]] = {}
    stats = {"linhas": 0, "truncados": 0, "sem_correspondencia": []}

    for annex, cest, tokens, desc in _cest_rows(page_html):
        if annex not in CEST_ST_ANNEXES:
            continue
        stats["linhas"] += 1
        code = cest.replace(".", "")
        cests.setdefault(
            code, {"cest": code, "segmento": code[:2], "descricao": desc.rstrip(".")}
        )
        for tok in tokens:
            digits = tok.replace(".", "")
            if not digits.isdigit():
                continue
            prefix = digits
            if prefix not in by_prefix:
                for size in (6, 4):
                    if len(digits) > size and digits[:size] in by_prefix:
                        prefix = digits[:size]
                        stats["truncados"] += 1
                        break
                else:
                    stats["sem_correspondencia"].append((cest, tok))
                    continue
            for leaf in by_prefix[prefix]:
                size, codes = best.get(leaf, (0, set()))
                if len(prefix) > size:
                    best[leaf] = (len(prefix), {code})
                elif len(prefix) == size:
                    codes.add(code)

    cest_rows = sorted(cests.values(), key=lambda r: r["cest"])
    cest_ncm = sorted(
        ({"ncm": leaf, "cest": c} for leaf, (_, codes) in best.items() for c in codes),
        key=lambda r: (r["ncm"], r["cest"]),
    )
    return cest_rows, cest_ncm, stats


# --------------------------------------------------------------------------
# Saída
# --------------------------------------------------------------------------


def write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def _read_or_fetch(local: str | None, url: str) -> bytes:
    if local:
        return Path(local).read_bytes()
    req = urllib.request.Request(url, headers={"User-Agent": "fiscal-tables-builder"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        return resp.read()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ncm-json", help="JSON local da nomenclatura do Siscomex")
    ap.add_argument("--tipi-docx", help=".docx local da TIPI")
    ap.add_argument("--cest-html", help="HTML local do Convênio ICMS 142/2018")
    args = ap.parse_args()

    raw_ncm = json.loads(_read_or_fetch(args.ncm_json, NCM_URL))
    ncm_rows = parse_ncm(raw_ncm)
    leaves = {r["codigo"] for r in ncm_rows if len(r["codigo"]) == 8}
    write_csv(DATA_DIR / "ncm.csv", ncm_rows, ["codigo", "descricao"])
    print(
        f"ncm.csv: {len(ncm_rows)} nós, {len(leaves)} NCMs "
        f"({raw_ncm.get('Data_Ultima_Atualizacao_NCM')}; {raw_ncm.get('Ato')})"
    )

    tipi_rows, updates = parse_tipi(_read_or_fetch(args.tipi_docx, TIPI_URL))
    tipi_codes = {r["ncm"] for r in tipi_rows}
    write_csv(DATA_DIR / "tipi.csv", tipi_rows, ["ncm", "aliquota_ipi"])
    print(
        f"tipi.csv: {len(tipi_rows)} NCMs; última atualização: "
        f"{updates[-1] if updates else '?'}; NCMs vigentes sem TIPI: "
        f"{len(leaves - tipi_codes)}; TIPI fora da NCM: {len(tipi_codes - leaves)}"
    )

    cest_rows, cest_ncm, stats = parse_cest(
        _read_or_fetch(args.cest_html, CEST_URL), leaves
    )
    write_csv(DATA_DIR / "cest.csv", cest_rows, ["cest", "segmento", "descricao"])
    write_csv(DATA_DIR / "cest_ncm.csv", cest_ncm, ["ncm", "cest"])
    print(
        f"cest.csv: {len(cest_rows)} CESTs de {stats['linhas']} linhas vigentes; "
        f"cest_ncm.csv: {len(cest_ncm)} pares, "
        f"{len({r['ncm'] for r in cest_ncm})} NCMs com CEST; "
        f"NCM/SH truncados: {stats['truncados']}; "
        f"sem correspondência: {len(stats['sem_correspondencia'])} "
        f"{stats['sem_correspondencia'][:10]}"
    )


if __name__ == "__main__":
    main()
