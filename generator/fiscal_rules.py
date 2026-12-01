"""Regras de ICMS da NF-e sintética: operação, CFOP, CST/CSOSN e alíquotas.

Fonte única para gerar e para auditar. As tabelas ficam em generator/data/:

- cfop.csv            CFOPs usados, com o grupo de regras (o CFOP interno
                      equivalente) e a descrição oficial (Ajuste SINIEF 07/01);
- cfop_cst.csv        matriz grupo de CFOP x regime -> CST/CSOSN permitidos,
                      com peso de sorteio e condição (isento, imune,
                      contribuinte). Peso 0 = permitido só pela condição;
- uf_icms.csv         alíquota interna modal e FCP por UF e vigência, com base
                      legal: histórico desde 2022 (majorações de 2023 a 2026),
                      conferido em 1º/11/2026. A alíquota é a vigente na data
                      de emissão da nota;
- combustiveis_adrem.csv  alíquota ad rem do ICMS monofásico (R$/L) por
                      vigência. Antes do início do regime (maio/2023 diesel,
                      junho/2023 gasolina) o combustível sai como ST retida.

Fluxo por item: `st_mode_for` decide se há ST (só NCM com CEST no Convênio
ICMS 142/2018, com taxa do esquema), `cfop_group_for` escolhe o grupo de
CFOP pela operação e pelo modo de ST, `cfop_for` aplica o âmbito
(5xxx interno, 6xxx interestadual) e `pick_cst` sorteia o CST/CSOSN da
matriz cuja classe de ST bate com o modo do item.
"""

import csv
import datetime
import random
from functools import lru_cache
from pathlib import Path

import yaml

DATA_DIR = Path(__file__).resolve().parent / "data"
_SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "danfe.yaml"

# Operações do documento: natureza da operação, finalidade (finNFe) e tipo
# (tpNF: 1 saída, 0 entrada). Só a devolução de venda é nota de entrada.
OPERATIONS = {
    "venda_terceiros": {
        "nat_op": [
            "Venda de mercadoria",
            "Venda de mercadoria adquirida de terceiros",
            "Venda",
            "Venda de mercadorias",
        ],
        "fin_nfe": "1",
    },
    "venda_producao": {
        "nat_op": [
            "Venda de produção do estabelecimento",
            "Venda de produção",
            "Venda",
        ],
        "fin_nfe": "1",
    },
    "transferencia": {
        "nat_op": ["Transferência entre filiais", "Transferência de mercadoria"],
        "fin_nfe": "1",
    },
    "devolucao_compra": {
        "nat_op": ["Devolução de compra para comercialização", "Devolução de compra"],
        "fin_nfe": "4",  # devolução: exige NFref com a NF-e de compra
    },
    "devolucao_venda": {
        # nota de ENTRADA emitida pelo próprio vendedor ao receber de volta
        # mercadoria vendida (cliente PF ou que não emite NF-e)
        "nat_op": ["Devolução de venda", "Devolução de venda de mercadoria"],
        "fin_nfe": "4",  # NFref com a NF-e de venda original
        "tp_nf": "0",
    },
    "bonificacao": {
        "nat_op": [
            "Remessa em bonificação",
            "Bonificação",
            "Remessa em bonificação, doação ou brinde",
        ],
        "fin_nfe": "1",
    },
    "remessa_conserto": {
        "nat_op": ["Remessa para conserto", "Remessa para conserto ou reparo"],
        "fin_nfe": "1",
    },
}
SALE_OPERATIONS = ("venda_terceiros", "venda_producao")
DEVOLUCOES = ("devolucao_compra", "devolucao_venda")

# CSTs do ICMS monofásico de combustíveis: valem também para o Simples
# Nacional (NT 2023.001, exceção da regra N12-20).
MONOFASICO_CSTS = ("02", "15", "53", "61")


def tp_nf(operation: str) -> str:
    return OPERATIONS[operation].get("tp_nf", "1")


# Classe de ST de cada CST/CSOSN; os ausentes são "sem".
CST_ST_CLASS = {
    "10": "substituto",
    "201": "substituto",
    "202": "substituto",
    "60": "substituido",
    "500": "substituido",
    "61": "monofasico",
}

# Grupo de CFOP (CFOP interno equivalente) por operação e modo de ST.
_CFOP_GROUP = {
    ("venda_terceiros", "sem"): "5102",
    ("venda_terceiros", "substituto"): "5403",
    ("venda_terceiros", "substituido"): "5405",
    ("venda_producao", "sem"): "5101",
    ("venda_producao", "substituto"): "5401",
    ("transferencia", "sem"): "5152",
    ("transferencia", "substituto"): "5409",
    ("transferencia", "substituido"): "5409",
    ("devolucao_compra", "sem"): "5202",
    ("devolucao_compra", "substituto"): "5411",
    ("devolucao_compra", "substituido"): "5411",
    ("bonificacao", "sem"): "5910",
    ("bonificacao", "substituto"): "5910",
    ("bonificacao", "substituido"): "5910",
    ("remessa_conserto", "sem"): "5915",
    ("devolucao_venda", "sem"): "1202",
    ("devolucao_venda", "substituto"): "1411",
    ("devolucao_venda", "substituido"): "1411",
}
# Venda interestadual a não contribuinte (EC 87/2015): CFOP próprio.
_CFOP_NAO_CONTRIBUINTE = {"5101": "6107", "5102": "6108"}

# Hortifrutigranjeiros em estado natural (Convênio ICMS 44/75): isentos.
ISENTO_PREFIXES = (
    "0407",
    "0701",
    "0702",
    "0703",
    "0704",
    "0705",
    "0706",
    "0707",
    "0708",
    "0709",
    "0803",
    "0804",
    "0805",
    "0806",
    "0807",
    "0808",
    "0809",
    "0810",
)
# Livros, jornais e periódicos: imunes (CF, art. 150, VI, d).
IMUNE_PREFIXES = ("4901", "4902", "4903")

# Origens com alíquota interestadual de 4% (Resolução do Senado 13/2012).
_ORIG_IMPORTADA = {"1", "2", "3", "8"}
# Regiões Sul e Sudeste, exceto ES: saídas delas para N, NE, CO e ES são a 7%.
_SUL_SUDESTE = {"MG", "PR", "RJ", "RS", "SC", "SP"}


# --------------------------------------------------------------------------
# Tabelas
# --------------------------------------------------------------------------


def _read_csv(name: str) -> list[dict]:
    with open(DATA_DIR / name, encoding="utf8", newline="") as f:
        return list(csv.DictReader(f))


@lru_cache(maxsize=1)
def cfop_table() -> dict[str, dict]:
    return {r["cfop"]: r for r in _read_csv("cfop.csv")}


@lru_cache(maxsize=1)
def cst_matrix() -> dict[tuple[str, str], tuple[dict, ...]]:
    """(grupo, regime) -> linhas da matriz; regime é "normal" ou "simples"."""
    out: dict[tuple[str, str], list[dict]] = {}
    for r in _read_csv("cfop_cst.csv"):
        row = dict(r, peso=float(r["peso"]))
        out.setdefault((r["grupo"], r["regime"]), []).append(row)
    return {k: tuple(v) for k, v in out.items()}


@lru_cache(maxsize=1)
def uf_rate_history() -> dict[str, list[tuple[datetime.date, float, float]]]:
    """UF -> [(início da vigência, alíquota interna modal, FCP)], em ordem."""
    out: dict[str, list[tuple[datetime.date, float, float]]] = {}
    for r in _read_csv("uf_icms.csv"):
        start = datetime.date.fromisoformat(r["inicio"])
        out.setdefault(r["uf"], []).append(
            (start, float(r["aliquota_interna"]), float(r["fcp"]))
        )
    return {k: sorted(v) for k, v in out.items()}


def uf_rates(day: datetime.date | None = None) -> dict[str, tuple[float, float]]:
    """UF -> (alíquota interna modal, FCP) vigentes na data (padrão: a mais recente)."""
    return {uf: internal_rate(uf, day) for uf in uf_rate_history()}


@lru_cache(maxsize=1)
def _adrem_table() -> dict[str, list[tuple[datetime.date, float]]]:
    out: dict[str, list[tuple[datetime.date, float]]] = {}
    for r in _read_csv("combustiveis_adrem.csv"):
        start = datetime.date.fromisoformat(r["inicio"])
        out.setdefault(r["produto"], []).append((start, float(r["ad_rem"])))
    return {k: sorted(v) for k, v in out.items()}


@lru_cache(maxsize=1)
def _config() -> dict:
    with open(_SCHEMA_PATH, encoding="utf8") as f:
        return yaml.safe_load(f)["profiles"].get("icms", {})


def pf_interstate_ratio() -> float:
    """Chance de a venda a pessoa física ser para outra UF (CFOP 6107/6108)."""
    return float(_config().get("pf_interestadual", 0.25))


# --------------------------------------------------------------------------
# Operação do documento
# --------------------------------------------------------------------------


def sample_operation(rng: random.Random, force_sale: bool = False) -> str:
    weights = _config().get("operations", {op: 1.0 for op in OPERATIONS})
    ops = [op for op in OPERATIONS if not force_sale or op in SALE_OPERATIONS]
    return rng.choices(ops, weights=[float(weights.get(op, 0.0)) for op in ops], k=1)[0]


def nat_op(operation: str, rng: random.Random) -> str:
    return rng.choice(OPERATIONS[operation]["nat_op"])


# --------------------------------------------------------------------------
# ST, CFOP e CST por item
# --------------------------------------------------------------------------


def ncm_status(ncm: str) -> str:
    """ "isento", "imune" ou "" (tributado), pelo NCM."""
    if ncm.startswith(ISENTO_PREFIXES):
        return "isento"
    if ncm.startswith(IMUNE_PREFIXES):
        return "imune"
    return ""


def fuel_product(ncm: str) -> str:
    return {"27101921": "diesel", "27101259": "gasolina"}.get(ncm, "")


def monofasico_start(product: str) -> datetime.date:
    return _adrem_table()[product][0][0]


def ad_rem(product: str, day: datetime.date) -> float:
    """Alíquota ad rem vigente na data (R$/L)."""
    value = None
    for start, v in _adrem_table()[product]:
        if day >= start:
            value = v
    if value is None:
        raise ValueError(f"{product}: sem regime monofásico em {day}")
    return value


def st_modes(operation: str, regime: str) -> tuple[str, ...]:
    """Modos de ST possíveis para mercadoria com CEST, por operação e regime.

    - venda de produção: o industrial é o substituto;
    - transferência: o ST já foi retido na entrada (substituído);
    - devoluções: replicam a nota original; no Simples só como substituído
      (CSOSN 500), pois a matriz de devolução não tem 201/202;
    - remessa para conserto: sem ST.
    """
    if operation == "remessa_conserto":
        return ()
    if operation == "venda_producao":
        return ("substituto",)
    if operation == "transferencia":
        return ("substituido",)
    if operation in DEVOLUCOES and regime != "normal":
        return ("substituido",)
    return ("substituto", "substituido")


def st_mode_for(
    rng: random.Random,
    operation: str,
    regime: str,
    kind: str,
    has_cest: bool,
    ncm: str,
    day: datetime.date,
    difal: bool = False,
) -> str:
    """ "sem", "substituto", "substituido" ou "monofasico" (None para serviço).

    `difal`: venda interestadual a não contribuinte. Não há ST para consumidor
    final; o imposto da UF de destino vai pela partilha (ICMSUFDest).
    """
    if kind == "service":
        return None
    if kind == "anp":
        product = fuel_product(ncm)
        return "monofasico" if day >= monofasico_start(product) else "substituido"
    modes = () if difal else st_modes(operation, regime)
    if not has_cest or not modes:
        return "sem"
    cfg = _config()
    if rng.random() >= float(cfg.get("st_ratio", 0.7)):
        return "sem"
    if len(modes) == 1:
        return modes[0]
    p_substituto = float(cfg.get("st_substituto_ratio", 0.3))
    return "substituto" if rng.random() < p_substituto else "substituido"


def cfop_group_for(operation: str, st_mode: str, kind: str) -> str:
    if kind == "service":
        return "5933"
    if kind == "anp":
        return "5656"
    return _CFOP_GROUP[(operation, st_mode)]


def cfop_for(group: str, interstate: bool, contribuinte: bool = True) -> str:
    """CFOP do grupo no âmbito da operação: interno (5xxx saída, 1xxx
    entrada) ou interestadual (6xxx/2xxx); venda interestadual a não
    contribuinte usa 6107/6108."""
    if not interstate:
        return group
    if not contribuinte and group in _CFOP_NAO_CONTRIBUINTE:
        return _CFOP_NAO_CONTRIBUINTE[group]
    first = str(int(group[0]) + 1)
    candidates = sorted(
        cfop
        for cfop, row in cfop_table().items()
        if row["grupo"] == group and cfop.startswith(first)
    )
    if not candidates:
        raise KeyError(f"grupo {group} sem CFOP interestadual")
    # o equivalente direto (mesmos 3 últimos dígitos) quando existe; senão o
    # único da tabela (ex.: 5405 -> 6404)
    same = first + group[1:]
    return same if same in candidates else candidates[0]


def regime_key(regime: str) -> str:
    return "normal" if regime == "normal" else "simples"


def allowed_csts(group: str, regime: str) -> set[str]:
    return {r["cst"] for r in cst_matrix().get((group, regime_key(regime)), ())}


def pick_cst(
    rng: random.Random,
    group: str,
    regime: str,
    st_mode: str,
    status: str,
    contribuinte: bool,
) -> str:
    """CST (regime normal) ou CSOSN (Simples/MEI) da matriz para o item."""
    rows = [
        r
        for r in cst_matrix()[(group, regime_key(regime))]
        if CST_ST_CLASS.get(r["cst"], "sem") == st_mode
    ]
    if st_mode == "sem" and status:
        forced = [r for r in rows if r["condicao"] == status]
        if forced:
            return forced[0]["cst"]
    credit_ok = contribuinte and regime != "mei"  # MEI não transfere crédito
    candidates = [
        r
        for r in rows
        if r["peso"] > 0
        and (r["condicao"] == "" or (r["condicao"] == "contribuinte" and credit_ok))
    ]
    if not candidates:
        raise ValueError(f"matriz sem CST para {group}/{regime}/{st_mode}")
    return rng.choices(
        [r["cst"] for r in candidates], weights=[r["peso"] for r in candidates], k=1
    )[0]


# --------------------------------------------------------------------------
# Alíquotas
# --------------------------------------------------------------------------


def internal_rate(uf: str, day: datetime.date | None = None) -> tuple[float, float]:
    """(alíquota interna modal, FCP) da UF vigentes na data, em %."""
    history = uf_rate_history()[uf]
    if day is None:
        return history[-1][1:]
    current = history[0][1:]
    for start, rate, fcp in history:
        if day >= start:
            current = (rate, fcp)
    return current


def interstate_rate(emit_uf: str, dest_uf: str, orig: str) -> float:
    if orig in _ORIG_IMPORTADA:
        return 4.0
    if emit_uf in _SUL_SUDESTE and dest_uf not in _SUL_SUDESTE:
        return 7.0
    return 12.0


def icms_rates(
    emit_uf: str, dest_uf: str, orig: str, day: datetime.date | None = None
) -> tuple[float, float]:
    """(pICMS, pFCP) da operação própria do emitente, vigentes na data."""
    if emit_uf == dest_uf:
        return internal_rate(emit_uf, day)
    return interstate_rate(emit_uf, dest_uf, orig), 0.0


# --------------------------------------------------------------------------
# IPI (TIPI)
# --------------------------------------------------------------------------


def ipi_for(regime: str, operation: str, kind: str, ncm: str):
    """(CST, alíquota) do IPI, ou None quando o emitente não é contribuinte.

    Só o estabelecimento industrial (venda de produção) no regime normal
    destaca IPI; o comerciante e o optante do Simples não geram o grupo.
    Alíquota da TIPI: "NT" -> CST 53 (saída não tributada), 0 -> CST 51
    (alíquota zero), > 0 -> CST 50 (saída tributada).
    """
    if regime != "normal" or operation != "venda_producao" or kind == "service":
        return None
    from generator.fiscal_catalog import ipi_rates  # evita import circular

    rate = ipi_rates()[ncm]
    if rate == "NT":
        return "53", 0.0
    p = float(rate)
    return ("50", p) if p > 0 else ("51", 0.0)


# --------------------------------------------------------------------------
# PIS/COFINS
# --------------------------------------------------------------------------

# Alíquotas concentradas do fabricante/importador no regime monofásico
# (PIS, COFINS), em %; a revenda sai com CST 04 (alíquota zero).
MONOFASICO_FABRICANTE = {
    "medicamentos": (2.10, 9.90),  # Lei 10.147/2000, art. 1º, I, a
    "perfumaria": (2.20, 10.30),  # Lei 10.147/2000, art. 1º, I, b
    "autopecas": (2.30, 10.80),  # Lei 10.485/2002, art. 3º, I
    "pneus": (2.00, 9.50),  # Lei 10.485/2002, art. 5º, I
}
PIS_COFINS_CUMULATIVO = (0.65, 3.00)  # Lucro Presumido
PIS_COFINS_NAO_CUMULATIVO = (1.65, 7.60)  # Lucro Real


@lru_cache(maxsize=1)
def _pis_cofins_table() -> dict[str, dict]:
    return {r["prefixo"]: r for r in _read_csv("pis_cofins.csv")}


def pis_cofins_rule(ncm: str):
    """Regra do prefixo mais específico que alcança o NCM, ou None."""
    table = _pis_cofins_table()
    for size in range(len(ncm), 1, -1):
        rule = table.get(ncm[:size])
        if rule:
            return rule
    return None


def pis_cofins_for(regime: str, operation: str, kind: str, ncm: str, cumulativo: bool):
    """(CST, pPIS, pCOFINS) de PIS/COFINS do item.

    - fora de venda: transferência sem incidência (08); devolução de venda
      (entrada) como outras operações de entrada (98); demais saídas
      (devolução de compra, bonificação, remessa) como outras saídas (49);
    - Simples/MEI (recolhe no DAS): 04 monofásico, 06 alíquota zero, 99 demais;
    - regime normal: monofásico -> 02 com alíquota concentrada na venda de
      produção, 04 na revenda; alíquota zero -> 06; demais -> 01 com
      0,65/3% (cumulativo) ou 1,65/7,6% (não cumulativo).
    """
    if operation not in SALE_OPERATIONS:
        cst = {"transferencia": "08", "devolucao_venda": "98"}.get(operation, "49")
        return cst, 0.0, 0.0
    rule = pis_cofins_rule(ncm) if kind != "service" else None
    kind_rule = rule["regime"] if rule else ""
    if regime != "normal":
        return (
            {"monofasico": "04", "aliquota_zero": "06"}.get(kind_rule, "99"),
            0.0,
            0.0,
        )
    if kind_rule == "aliquota_zero":
        return "06", 0.0, 0.0
    if kind_rule == "monofasico":
        rates = MONOFASICO_FABRICANTE.get(rule["grupo"])
        if operation == "venda_producao" and rates:
            return ("02", *rates)
        return "04", 0.0, 0.0
    return ("01", *(PIS_COFINS_CUMULATIVO if cumulativo else PIS_COFINS_NAO_CUMULATIVO))


# Grupo XML de PIS/COFINS por CST (MOC NF-e 4.00).
def pis_cofins_group(cst: str) -> str:
    if cst in ("01", "02"):
        return "Aliq"
    if cst in ("04", "05", "06", "07", "08", "09"):
        return "NT"
    return "Outr"
