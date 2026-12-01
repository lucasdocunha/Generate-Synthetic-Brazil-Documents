"""Catálogo fiscal: tabelas oficiais (NCM, TIPI, CEST) e itens derivados delas."""

import random
import xml.etree.ElementTree as ET

import pytest

from generator import code_tables
from generator import fiscal_catalog as fc
from generator.danfe import generate_danfe

NS = "{http://www.portalfiscal.inf.br/nfe}"


def test_tabelas_carregam_e_sao_consistentes():
    leaves = set(fc.ncm_leaves())
    assert len(leaves) > 10_000
    assert all(len(n) == 8 and n.isdigit() for n in leaves)
    # TIPI cobre exatamente a NCM vigente
    assert set(fc.ipi_rates()) == leaves
    assert all(v == "NT" or float(v) >= 0 for v in fc.ipi_rates().values())
    # todo NCM com CEST existe na NCM vigente
    assert set(fc.cest_by_ncm()) <= leaves


def test_descricao_composta_pela_hierarquia():
    # folha "Prenhes ou com cria ao pé" só faz sentido com os ancestrais
    assert fc.segments("01022911")[-1] == "Prenhes ou com cria ao pé"
    assert "Bovinos domésticos" in fc.full_description("01022911")
    assert fc.base_description("27101931") == "Óleos lubrificantes sem aditivos"
    assert fc.base_description("64052000").lower().startswith("calçado")


def test_nenhuma_descricao_base_vazia_ou_generica():
    generic = {"outros", "outras", "outro", "outra"}
    for ncm in fc.ncm_leaves():
        base = fc.base_description(ncm)
        assert base.strip(), ncm
        assert base.lower() not in generic, ncm


@pytest.mark.parametrize("seed", range(5))
def test_sorteio_respeita_exclusoes_e_limites(seed):
    rng = random.Random(seed)
    leaves = set(fc.ncm_leaves())
    for _ in range(500):
        ncm = fc.sample_ncm(rng)
        assert ncm in leaves
        assert not ncm.startswith(fc.EXCLUDED_PREFIXES)
        xprod = fc.describe(ncm, rng)
        assert 0 < len(xprod) <= fc.XPROD_MAX


def test_gtin13_tem_dv_valido():
    rng = random.Random(0)
    for _ in range(200):
        g = fc.gtin13(rng)
        assert len(g) == 13 and g[:3] in ("789", "790")
        assert fc.gtin_check_digit(g[:12]) == g[-1]
    # exemplo canônico de EAN-13 da GS1: 4006381333931
    assert fc.gtin_check_digit("400638133393") == "1"


def test_itens_especiais_usam_ncm_e_cest_vigentes():
    leaves = set(fc.ncm_leaves())
    cests = fc.cest_by_ncm()
    for name, cat in code_tables.SPECIAL_PRODUCT_CATEGORIES.items():
        if cat["kind"] == "service":
            continue
        assert cat["ncm"] in leaves, name
        for variant in cat["variants"]:
            if "cest" in variant:
                assert variant["cest"] in cests[cat["ncm"]], (name, variant)


@pytest.mark.parametrize("seed", range(30))
def test_nfe_gerada_so_tem_ncm_vigente_e_gtin_valido(seed):
    xml, _ = generate_danfe(seed=seed, profile_overrides={"special_items": True})
    root = ET.fromstring(xml)
    leaves = set(fc.ncm_leaves())
    for prod in root.iter(f"{NS}prod"):
        ncm = prod.find(f"{NS}NCM").text
        assert ncm == "00" or ncm in leaves, ncm
        ean = prod.find(f"{NS}cEAN").text
        assert ean == prod.find(f"{NS}cEANTrib").text
        if ean != "SEM GTIN":
            assert fc.gtin_check_digit(ean[:12]) == ean[-1], ean
        assert len(prod.find(f"{NS}xProd").text) <= fc.XPROD_MAX


def test_reprodutivel_por_seed():
    assert generate_danfe(seed=11)[0] == generate_danfe(seed=11)[0]


# --- Faixa de preço e unidade por tipo de mercadoria ---------------------------


def test_todo_ncm_sorteavel_tem_faixa_de_preco_valida():
    for ncm in (n for ch in fc._eligible_by_chapter().values() for n in ch):
        for row in fc.goods_rows(ncm):
            lo, hi = row["preco"]
            assert 0 < lo < hi, (ncm, row)
            assert row["peso"] > 0
            assert len(row["unidade"]) <= 3  # cabe na coluna UN do DANFE


def test_prefixo_mais_especifico_vence():
    assert fc.goods_rows("73181500")[0]["categoria"].startswith("parafusos")
    assert fc.goods_rows("73269090")[0]["categoria"] == "outras obras de ferro e aço"
    assert {r["unidade"] for r in fc.goods_rows("64039990")} == {"PAR"}
    assert fc.goods_rows("84713012")[0]["categoria"] == "notebooks"


@pytest.mark.parametrize("seed", range(5))
def test_preco_dentro_da_faixa_e_quantidade_inversa_ao_preco(seed):
    rng = random.Random(seed)
    for ncm in ("73181500", "84295219", "02013000", "85444200"):
        for _ in range(50):
            unit, price, _cat = fc.unit_and_price(ncm, rng)
            row = next(r for r in fc.goods_rows(ncm) if r["unidade"] == unit)
            lo, hi = row["preco"]
            assert lo - 0.01 <= price <= hi + 0.01
            qty = fc.quantity_for(unit, price, rng)
            assert qty > 0
            if unit in ("UN", "PC", "CX"):
                assert qty == int(qty)
    # máquina pesada: quantidade baixa; parafuso: quantidade alta
    rng = random.Random(0)
    big = [fc.quantity_for("UN", 500_000.0, rng) for _ in range(50)]
    small = [fc.quantity_for("UN", 0.5, rng) for _ in range(50)]
    assert max(big) <= 1 and min(small) >= 100
