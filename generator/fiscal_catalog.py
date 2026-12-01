"""Catálogo fiscal de mercadorias: NCM oficial, descrição, unidade e GTIN.

Lê as tabelas versionadas em `generator/data/` (geradas por
`tools/build_fiscal_tables.py` a partir do Siscomex, da TIPI e do Convênio
ICMS 142/2018) e oferece o sorteio de um NCM vigente com descrição, unidade,
faixas de quantidade/preço e GTIN coerentes entre si.

Tudo consome o `random.Random` recebido, para manter a reprodutibilidade
por seed.
"""

import csv
import math
import random
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

import yaml

DATA_DIR = Path(__file__).resolve().parent / "data"
_SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "danfe.yaml"

# NCMs que exigem grupos do XML que o sorteio genérico não preenche. Ficam
# fora do sorteio; combustíveis e medicamentos entram só pelo caminho de
# itens especiais (`code_tables.SPECIAL_PRODUCT_CATEGORIES`), que gera
# <comb> e <med>.
EXCLUDED_PREFIXES = (
    "2207",  # álcool etílico: <comb> com código ANP
    "2710",  # combustíveis e lubrificantes: <comb>
    "2711",  # GLP e gás natural: <comb>
    "3002",  # vacinas, soros, hemoderivados: registro ANVISA, <med>
    "3003",  # medicamentos: <med> com cProdANVISA
    "3004",  # medicamentos: <med> com cProdANVISA
    "8701",
    "8702",
    "8703",
    "8704",
    "8705",  # veículos novos: <veicProd>
    "8711",  # motocicletas: <veicProd>
    "9301",
    "9302",
    "9303",  # armas: <arma>
)


# --------------------------------------------------------------------------
# Tabelas
# --------------------------------------------------------------------------


def _read_csv(name: str) -> list[dict]:
    with open(DATA_DIR / name, encoding="utf8", newline="") as f:
        return list(csv.DictReader(f))


@lru_cache(maxsize=1)
def ncm_nodes() -> dict[str, str]:
    """Todos os nós da NCM: dígitos (2 a 8) -> descrição."""
    return {r["codigo"]: r["descricao"] for r in _read_csv("ncm.csv")}


@lru_cache(maxsize=1)
def ncm_leaves() -> tuple[str, ...]:
    """NCMs de 8 dígitos vigentes, ordenados."""
    return tuple(sorted(c for c in ncm_nodes() if len(c) == 8))


@lru_cache(maxsize=1)
def ipi_rates() -> dict[str, str]:
    """NCM -> alíquota de IPI da TIPI ("NT" ou percentual como texto)."""
    return {r["ncm"]: r["aliquota_ipi"] for r in _read_csv("tipi.csv")}


@lru_cache(maxsize=1)
def cest_by_ncm() -> dict[str, tuple[str, ...]]:
    """NCM -> CESTs (Convênio ICMS 142/2018) que o alcançam."""
    out: dict[str, list[str]] = {}
    for r in _read_csv("cest_ncm.csv"):
        out.setdefault(r["ncm"], []).append(r["cest"])
    return {k: tuple(v) for k, v in out.items()}


def segments(ncm: str) -> list[str]:
    """Descrições do capítulo até o item, sem repetições consecutivas."""
    nodes = ncm_nodes()
    parts: list[str] = []
    for size in (2, 4, 5, 6, 7, 8):
        text = nodes.get(ncm[:size])
        if text and not (parts and text.lower() == parts[-1].lower()):
            parts.append(text)
    return parts


def full_description(ncm: str) -> str:
    return ": ".join(segments(ncm))


# --------------------------------------------------------------------------
# Sorteio de NCM
# --------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _catalog_config() -> dict:
    with open(_SCHEMA_PATH, encoding="utf8") as f:
        return yaml.safe_load(f)["profiles"].get("catalog", {})


@lru_cache(maxsize=1)
def _eligible_by_chapter() -> dict[str, tuple[str, ...]]:
    out: dict[str, list[str]] = {}
    for ncm in ncm_leaves():
        if ncm.startswith(EXCLUDED_PREFIXES):
            continue
        out.setdefault(ncm[:2], []).append(ncm)
    return {k: tuple(v) for k, v in out.items()}


def chapter_weights() -> dict[str, float]:
    cfg = _catalog_config().get("chapter_weights", {})
    default = float(cfg.get("default", 1.0))
    return {ch: float(cfg.get(ch, default)) for ch in sorted(_eligible_by_chapter())}


def sample_ncm(rng: random.Random) -> str:
    """Sorteia o capítulo pelos pesos do esquema e um NCM uniforme dentro dele."""
    weights = chapter_weights()
    chapters = list(weights)
    ch = rng.choices(chapters, weights=[weights[c] for c in chapters], k=1)[0]
    return rng.choice(_eligible_by_chapter()[ch])


# --------------------------------------------------------------------------
# Descrição do produto (xProd)
# --------------------------------------------------------------------------

_GENERIC_RE = re.compile(r"^(outr[oa]s?|os demais|as demais|demais)$", re.I)
_OTHERS_PREFIX_RE = re.compile(r"^outr[oa]s?\s*,?\s+", re.I)
# Segmentos que qualificam a mercadoria do nó-pai em vez de nomeá-la:
# começam com preposição/conjunção ("De aviação", "Sem aditivos", "Que
# contenham mercúrio") ou com adjetivo/particípio ("Munidos de peças de
# conexão", "Capazes de funcionar...", "Polido ou brunido").
_QUALIFIER_RE = re.compile(
    r"^(de|do|da|dos|das|com|sem|para|em|n[ãa]o|que|exceto|mesmo|cujo|cuja|"
    r"contendo|tipo|do tipo|segundo|apenas|unicamente|exclusivamente|"
    r"incluindo|inclusive|simplesmente|à|às|ao|aos|na|nas|no|nos|contra|"
    r"capaz(es)?|própri[oa]s?|prenhes|inteir[oa]s?|crus?|simples|nov[oa]s?|"
    r"viv[oa]s?|fresc[oa]s?|sec[oa]s?|tint[oa]s?)\b",
    re.I,
)
# Heurística mais solta, só para a folha: primeira palavra com cara de
# particípio/adjetivo ("Munidos", "Polido", "Reforçadas", "Laváveis").
_PARTICIPLE_RE = re.compile(r"^\w+(ad[oa]s?|id[oa]s?|áveis|ável|íveis|ível)\b", re.I)
# Folhas que sozinhas não dizem qual é a mercadoria ("Partes", "Sais").
_WEAK_LEAVES = {
    "partes",
    "partes e acessórios",
    "acessórios",
    "sais",
    "pós",
    "perfis",
    "barras",
    "tecidos",
    "fios",
    "chapas",
    "tubos",
    "máquinas e aparelhos",
    "aparelhos",
    "máquinas",
    "desperdícios e resíduos",
    "ésteres",
    "misturas",
}
_PARTS_LEAVES = {"partes", "partes e acessórios", "acessórios"}
# Substantivos frequentes na NCM que terminam como particípio.
_NOUNS_LIKE_PARTICIPLE = {
    "tecido",
    "tecidos",
    "bordado",
    "bordados",
    "laminados",
    "fermentados",
    "enchidos",
    "granulados",
    "aglomerados",
    "derivados",
    "preparados",
    "concentrados",
    "estrados",
    "telhados",
    "cadeados",
    "dados",
    "fios",
    "mercado",
    "selados",
    "teclados",
    "cercados",
    "vestidos",
    "fluidos",
    "fluídos",
    "líquidos",
    "liquidos",
    "ácidos",
    "acidos",
    "óxidos",
    "oxidos",
    "hidróxidos",
    "hidroxidos",
    "nitretos",
    "sólidos",
    "solidos",
    "gado",
    "pescado",
    "pescados",
    "bolinados",
    "condimentados",
    "ácido",
    "acido",
    "amido",
    "amidos",
    "cevada",
    "bebidas",
    "bebida",
    "óxido",
    "dióxido",
    "peróxido",
    "peróxidos",
    "pentóxido",
    "trióxido",
    "monóxido",
    "nitrido",
    "carbonatado",
    "torrado",
    "fosfatos",
    "cloridrato",
    "sulfato",
    "sulfatos",
}


def _is_qualifier(text: str, strict: bool = False) -> bool:
    """True se `text` qualifica a mercadoria do nó-pai em vez de nomeá-la.

    `strict` desliga a heurística de particípio: usada ao procurar o
    ancestral que nomeia a mercadoria, onde "Outro calçado" não pode ser
    descartado por "calçado" terminar em "-ado".
    """
    if _QUALIFIER_RE.match(text):
        return True
    if strict:
        return False
    first = text.split(" ", 1)[0].strip(",").lower()
    return first not in _NOUNS_LIKE_PARTICIPLE and bool(_PARTICIPLE_RE.match(text))


# Só parênteses precedidos de espaço: "Poli(acetato de vinila)" é um nome.
_PAREN_RE = re.compile(r"\s+\([^()]*\)")
_QUOTES_RE = re.compile(r"[\"“”]")
_TRAILING_CONJ_RE = re.compile(r"\s+(e|ou|de|da|do|com|para|em|a|o)$", re.I)

XPROD_MAX = 120

_ABBREVIATIONS = {
    "parafusos": "PARAF",
    "para": "P/",
    "com": "C/",
    "sem": "S/",
    "aparelhos": "APAR",
    "máquinas": "MAQ",
    "maquinas": "MAQ",
    "equipamentos": "EQUIP",
    "acessórios": "ACESS",
    "acessorios": "ACESS",
    "unidades": "UNID",
    "embalagem": "EMB",
    "industrial": "IND",
    "preparações": "PREP",
    "preparacoes": "PREP",
}


def _shorten(text: str, limit: int) -> str:
    text = _QUOTES_RE.sub("", _PAREN_RE.sub("", text))
    text = re.split(r"[;:]", text, maxsplit=1)[0].strip()
    if len(text) > limit and ", " in text:
        # corta nas vírgulas, mas sem deixar um resto curto demais ("Pós")
        pieces = text.split(", ")
        out = pieces[0]
        for piece in pieces[1:]:
            if len(out) >= 18 or len(out) + 2 + len(piece) > limit:
                break
            out = f"{out}, {piece}"
        text = out
    if len(text) > limit:
        cut = text[:limit].rsplit(" ", 1)[0]
        text = cut or text[:limit]
    text = _TRAILING_CONJ_RE.sub("", text.rstrip(" ,.-"))
    return text.strip()


def _strip_others(text: str) -> str:
    stripped = _OTHERS_PREFIX_RE.sub("", text)
    return stripped if stripped != text and stripped else text


def base_description(ncm: str) -> str:
    """Nome do produto a partir da hierarquia oficial, sem formatação.

    Usa o segmento mais específico que não é genérico ("Outros"). Se ele for
    só um qualificador ("Sem aditivos", "De aviação", "Munidos de peças de
    conexão"), é anexado ao ancestral mais próximo que nomeia a mercadoria.
    """
    segs = segments(ncm)[1:] or segments(ncm)  # sem o capítulo
    leaf_idx = None
    for i in range(len(segs) - 1, -1, -1):
        if not _GENERIC_RE.match(segs[i]):
            leaf_idx = i
            break
    if leaf_idx is None:
        return _shorten(segs[0], 60)

    leaf = _strip_others(segs[leaf_idx])
    qualifier = _is_qualifier(leaf)
    weak = _shorten(leaf, 80).lower() in _WEAK_LEAVES
    if not qualifier and not weak:
        return _shorten(leaf, 80)

    for j in range(leaf_idx - 1, -1, -1):
        anc = _strip_others(segs[j])
        if (
            _GENERIC_RE.match(segs[j])
            or _is_qualifier(anc, strict=True)
            or _shorten(anc, 80).lower() in _WEAK_LEAVES
        ):
            continue
        head = _shorten(anc, 50)
        if qualifier:
            qual = _shorten(leaf, 45)
            return f"{head} {qual[0].lower()}{qual[1:]}"
        leaf_short = _shorten(leaf, 30)
        if leaf_short.lower() in _PARTS_LEAVES:
            return f"{leaf_short} de {head[0].lower()}{head[1:]}"
        if leaf_short.split(" ")[0].lower() in head.lower():
            return head
        return f"{leaf_short} de {head[0].lower()}{head[1:]}"
    return _shorten(leaf, 80)


def _strip_accents(text: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn"
    )


def _abbreviate(text: str) -> str:
    def repl(m):
        word = m.group(0)
        return _ABBREVIATIONS.get(word.lower(), word)

    return re.sub(r"[A-Za-zÀ-ÿ]+", repl, text)


_BRAND_HEADS = [
    "Val",
    "Nor",
    "Tec",
    "Pol",
    "Mar",
    "Bra",
    "Sul",
    "Ita",
    "Lum",
    "Fort",
    "Prim",
    "Gal",
    "Ver",
    "Alt",
    "Cris",
    "Duo",
    "Max",
    "Ner",
    "Ori",
    "Zan",
]
_BRAND_TAILS = [
    "tek",
    "plas",
    "flex",
    "max",
    "line",
    "fer",
    "lar",
    "via",
    "sul",
    "tron",
    "quim",
    "mix",
    "nor",
    "pel",
    "vix",
    "lux",
    "far",
    "san",
    "ton",
    "bel",
]


def brand(rng: random.Random) -> str:
    """Marca sintética por sílabas (não usa marcas reais)."""
    return rng.choice(_BRAND_HEADS) + rng.choice(_BRAND_TAILS)


def describe(ncm: str, rng: random.Random) -> str:
    """xProd com variações de formato de ERP: caixa alta, sem acentos,
    abreviações e sufixo de referência/modelo/marca."""
    text = base_description(ncm)
    text = text[0].upper() + text[1:]
    if rng.random() < 0.3:
        text = _abbreviate(text)
    if rng.random() < 0.6:
        text = text.upper()
        if rng.random() < 0.5:
            text = _strip_accents(text)

    r = rng.random()
    if r < 0.2:
        suffix = f"REF {rng.randint(100, 99999)}"
    elif r < 0.35:
        suffix = f"MOD {rng.choice('ABCDEFGHKLMPRSTX')}{rng.randint(10, 999)}"
    elif r < 0.5:
        suffix = brand(rng)
        if text.isupper():
            suffix = suffix.upper()
    else:
        suffix = ""
    if suffix:
        sep = rng.choice([" ", " - "])
        if len(text) + len(sep) + len(suffix) <= XPROD_MAX:
            text = f"{text}{sep}{suffix}"
    return text[:XPROD_MAX].rstrip()


# --------------------------------------------------------------------------
# Unidade, quantidade e preço
# --------------------------------------------------------------------------

# Unidade comercial e faixa de preço por tipo de mercadoria ficam em
# generator/data/mercadorias.csv: linhas por capítulo da NCM, refinadas por
# posição/subposição quando o capítulo mistura mercadorias muito diferentes
# (vale o prefixo mais específico). Cada linha traz a unidade, o peso de
# sorteio e a faixa de preço naquela unidade: referência aproximada de mercado
# B2B, não cotação.

# Unidades de medida (quantidade fracionária) e teto de quantidade por linha.
_MEASURE_UNITS = {
    "KG": 5000,
    "TON": 60,
    "G": 2000,
    "LT": 5000,
    "L": 20000,
    "M": 3000,
    "M2": 2000,
    "M3": 80,
}
_COUNT_MAX = 2000  # teto de quantidade em unidades contáveis
# Valor típico de uma linha de NF-e B2B (R$), sorteado em escala log.
_LINE_VALUE = (80.0, 80000.0)

# Unidades de mercadoria vendida no varejo com código de barras.
_GTIN_UNITS = {
    "UN",
    "PC",
    "CX",
    "PCT",
    "PAR",
    "JG",
    "FD",
    "FR",
    "GL",
    "GF",
    "RL",
    "RS",
    "DZ",
}


@lru_cache(maxsize=1)
def _goods_table() -> dict[str, tuple[dict, ...]]:
    """prefixo -> linhas (unidade, peso, faixa de preço) de mercadorias.csv."""
    out: dict[str, list[dict]] = {}
    for r in _read_csv("mercadorias.csv"):
        row = {
            "unidade": r["unidade"],
            "peso": float(r["peso"]),
            "preco": (float(r["preco_min"]), float(r["preco_max"])),
            "categoria": r["categoria"],
        }
        out.setdefault(r["prefixo"], []).append(row)
    return {k: tuple(v) for k, v in out.items()}


def goods_rows(ncm: str) -> tuple[dict, ...]:
    """Linhas do prefixo mais específico que alcança o NCM."""
    table = _goods_table()
    for size in range(len(ncm), 1, -1):
        rows = table.get(ncm[:size])
        if rows:
            return rows
    raise KeyError(f"NCM {ncm} sem faixa de preço em mercadorias.csv")


def _log_uniform(rng: random.Random, lo: float, hi: float) -> float:
    return math.exp(rng.uniform(math.log(lo), math.log(hi)))


def unit_and_price(ncm: str, rng: random.Random) -> tuple[str, float, str]:
    """(unidade, preço unitário, categoria) do item, pela tabela de mercadorias.

    O preço é sorteado em escala log dentro da faixa, porque as faixas cobrem
    ordens de grandeza (ex.: máquinas de R$ 150 a R$ 60 mil).
    """
    rows = goods_rows(ncm)
    row = rng.choices(rows, weights=[r["peso"] for r in rows], k=1)[0]
    lo, hi = row["preco"]
    price = _log_uniform(rng, lo, hi)
    price = round(price, 4 if price < 1 else 2)
    return row["unidade"], price, row["categoria"]


def quantity_for(unit: str, price: float, rng: random.Random) -> float:
    """Quantidade coerente com o preço: valor de linha plausível / preço.

    Item caro sai com 1 ou 2 unidades; item barato, com dezenas ou centenas.
    Unidades de medida (KG, M, LT...) têm quantidade fracionária.
    """
    target = _log_uniform(rng, *_LINE_VALUE) / price
    if unit in _MEASURE_UNITS:
        return round(min(max(target, 0.1), _MEASURE_UNITS[unit]), 4)
    return float(min(max(round(target), 1), _COUNT_MAX))


# --------------------------------------------------------------------------
# GTIN
# --------------------------------------------------------------------------


def gtin_check_digit(body: str) -> str:
    """Dígito verificador GS1 (módulo 10) de um GTIN-8/12/13/14 sem o DV:
    pesos 3 e 1 alternados a partir do dígito mais à direita."""
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return str((10 - total % 10) % 10)


def gtin13(rng: random.Random) -> str:
    """GTIN-13 com prefixo GS1 Brasil (789/790) e dígito verificador válido.

    Exceção consciente à política de DVs corrompidos (CPF, CNPJ, chave): GTIN
    não identifica pessoa nem documento fiscal, e um DV inválido seria
    rejeitado por qualquer validador de NF-e.
    """
    base = rng.choice(["789", "790"]) + f"{rng.randint(0, 999_999_999):09d}"
    return base + gtin_check_digit(base)


def gtin_for(unit: str, rng: random.Random) -> str:
    """GTIN do item ou "SEM GTIN" (NT 2017.001), conforme unidade e taxa do esquema."""
    rate = float(_catalog_config().get("gtin", 0.45))
    if unit in _GTIN_UNITS and rng.random() < rate:
        return gtin13(rng)
    return "SEM GTIN"
