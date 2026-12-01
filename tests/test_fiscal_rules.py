"""Regras de ICMS: operação, CFOP, CST/CSOSN, alíquotas e estrutura do XML."""

import copy
import datetime
import random
import xml.etree.ElementTree as ET

import pytest

from generator import code_tables, fiscal_catalog
from generator import fiscal_rules as fr
from generator.danfe import generate_danfe
from validation.schemas import validate_field_values

NS = "{http://www.portalfiscal.inf.br/nfe}"


def test_matriz_cobre_toda_combinacao_que_o_gerador_produz():
    rng = random.Random(0)
    for op in fr.OPERATIONS:
        for regime in ("normal", "simples", "mei"):
            for mode in ("sem", *fr.st_modes(op, regime)):
                group = fr.cfop_group_for(op, mode, "goods")
                for status in ("", "isento", "imune"):
                    for contribuinte in (True, False):
                        cst = fr.pick_cst(
                            rng, group, regime, mode, status, contribuinte
                        )
                        assert cst in fr.allowed_csts(group, regime)
                        assert fr.CST_ST_CLASS.get(cst, "sem") == mode


def test_todo_grupo_tem_cfop_interno_e_interestadual():
    groups = {r["grupo"] for r in fr.cfop_table().values()}
    for g in groups:
        assert fr.cfop_for(g, False) == g
        # saída 5 -> 6; entrada 1 -> 2
        assert fr.cfop_for(g, True).startswith(str(int(g[0]) + 1))
    assert fr.cfop_for("5405", True) == "6404"  # substituído interestadual


def test_csosn_com_credito_so_para_contribuinte_e_nunca_mei():
    rng = random.Random(1)
    for _ in range(300):
        assert fr.pick_cst(rng, "5102", "simples", "sem", "", False) != "101"
        assert fr.pick_cst(rng, "5102", "mei", "sem", "", True) != "101"
        assert fr.pick_cst(rng, "5403", "mei", "substituto", "", True) == "202"


def test_isento_e_imune_forcam_cst():
    rng = random.Random(2)
    assert fr.ncm_status("07020000") == "isento"  # tomates frescos
    assert fr.ncm_status("49019900") == "imune"  # livros
    assert fr.pick_cst(rng, "5102", "normal", "sem", "isento", True) == "40"
    assert fr.pick_cst(rng, "5102", "normal", "sem", "imune", True) == "41"
    assert fr.pick_cst(rng, "5102", "simples", "sem", "isento", True) == "400"
    assert fr.pick_cst(rng, "5102", "simples", "sem", "imune", True) == "300"


def test_aliquotas_interestaduais():
    assert fr.interstate_rate("SP", "BA", "0") == 7.0  # Sul/Sudeste -> NE
    assert fr.interstate_rate("SP", "ES", "0") == 7.0  # ES fica fora do grupo
    assert fr.interstate_rate("BA", "SP", "0") == 12.0
    assert fr.interstate_rate("SP", "PR", "0") == 12.0
    assert fr.interstate_rate("SP", "BA", "1") == 4.0  # importado
    assert fr.icms_rates("RJ", "RJ", "0") == (20.0, 2.0)  # interna + FCP
    assert len(fr.uf_rates()) == 27


def test_ad_rem_e_inicio_do_monofasico():
    assert fr.ad_rem("diesel", datetime.date(2023, 5, 1)) == 0.9456
    assert fr.ad_rem("gasolina", datetime.date(2025, 1, 31)) == 1.3721
    assert fr.ad_rem("gasolina", datetime.date(2025, 2, 1)) == 1.47
    with pytest.raises(ValueError):
        fr.ad_rem("gasolina", datetime.date(2023, 5, 31))
    rng = random.Random(0)
    before = datetime.date(2023, 3, 1)
    after = datetime.date(2024, 3, 1)
    assert (
        fr.st_mode_for(
            rng, "venda_terceiros", "normal", "anp", True, "27101259", before
        )
        == "substituido"
    )
    assert (
        fr.st_mode_for(rng, "venda_terceiros", "normal", "anp", True, "27101259", after)
        == "monofasico"
    )


@pytest.mark.parametrize("seed", range(60))
def test_nfe_gerada_passa_na_auditoria_fiscal(seed):
    _, fv = generate_danfe(seed=seed, profile_overrides={"special_items": True})
    assert validate_field_values("danfe", fv) == []


def test_auditoria_detecta_incoerencias():
    _, fv = generate_danfe(seed=3, profile_overrides={"regime": "normal"})
    assert validate_field_values("danfe", fv) == []

    def errors(mutate):
        g = copy.deepcopy(fv)
        mutate(g["items"][0])
        return " ".join(validate_field_values("danfe", g))

    flip = {"5": "6", "6": "5"}
    assert "idDest" in errors(
        lambda it: it.update(CFOP=flip[it["CFOP"][0]] + it["CFOP"][1:])
    )
    assert "no regime normal" in errors(lambda it: it.update(CST="102"))
    assert "NCM vigente" in errors(lambda it: it.update(NCM="73189999"))
    assert "não alcança" in errors(lambda it: it.update(CEST="9999999"))


@pytest.mark.parametrize("operation", list(fr.OPERATIONS))
def test_operacao_define_cfop_natop_e_destinatario(operation, monkeypatch):
    monkeypatch.setattr(fr, "sample_operation", lambda rng, force_sale=False: operation)
    xml, fv = generate_danfe(seed=7, profile_overrides={"issqn": False})
    root = ET.fromstring(xml)
    ide = root.find(f".//{NS}ide")
    assert ide.find(f"{NS}natOp").text in fr.OPERATIONS[operation]["nat_op"]
    assert ide.find(f"{NS}finNFe").text == fr.OPERATIONS[operation]["fin_nfe"]
    for it in fv["items"]:
        assert fr.cfop_table()[it["CFOP"]]["operacao"] in (operation, "servico") or (
            it["kind"] == "anp" and operation == "venda_terceiros"
        )
    if operation not in fr.SALE_OPERATIONS and operation != "devolucao_venda":
        assert fv["dest_doc_type"] == "cnpj"
    if operation == "transferencia":
        assert fv["dest_doc"][:8] == fv["emit_cnpj"][:8]
        assert fv["dest_doc"] != fv["emit_cnpj"]
        assert fv["dest_xNome"] == fv["emit_xNome"]
    if operation == "devolucao_compra":
        ref = root.find(f".//{NS}NFref/{NS}refNFe").text
        assert ref[6:20] == fv["dest_doc"]  # NF-e de compra emitida pelo fornecedor
    assert validate_field_values("danfe", fv) == []


def test_xml_grupos_de_icms_cest_e_totais_monofasico():
    seen = set()
    for seed in range(150):
        xml, fv = generate_danfe(seed=seed, profile_overrides={"special_items": True})
        inf = ET.fromstring(xml).find(f".//{NS}infNFe")
        for det, it in zip(inf.findall(f"{NS}det"), fv["items"], strict=False):
            prod = det.find(f"{NS}prod")
            names = [c.tag.replace(NS, "") for c in prod]
            if it.get("CEST"):
                assert names[names.index("NCM") + 1] == "CEST"
                assert it["CEST"] in fiscal_catalog.cest_by_ncm()[it["NCM"]]
            icms = det.find(f"{NS}imposto/{NS}ICMS")
            if it["kind"] == "service":
                assert icms is None
                continue
            groups = (
                code_tables.CSOSN_GROUPS
                if len(it["CST"]) == 3
                else code_tables.ICMS_CST_GROUPS
            )
            tag = icms[0].tag.replace(NS, "")
            assert tag == groups[it["CST"]]["tag"]
            seen.add(tag)
        tot = inf.find(f"{NS}total/{NS}ICMSTot")
        names = [c.tag.replace(NS, "") for c in tot]
        if fv["totals"]["vICMSMonoRet"]:
            i = names.index("vProd")
            assert names[i - 2 : i] == ["qBCMonoRet", "vICMSMonoRet"]
            seen.add("mono")
    assert {
        "ICMS00",
        "ICMS10",
        "ICMS60",
        "ICMS61",
        "ICMSSN102",
        "ICMSSN500",
        "mono",
    } <= seen


# --- Fase 4: IPI (TIPI), PIS/COFINS e vTotTrib --------------------------------


def test_ipi_so_para_industrial_e_pela_tipi():
    assert fr.ipi_for("normal", "venda_terceiros", "goods", "73181500") is None
    assert fr.ipi_for("simples", "venda_producao", "goods", "73181500") is None
    assert fr.ipi_for("normal", "venda_producao", "goods", "73181500") == ("50", 6.5)
    assert fr.ipi_for("normal", "venda_producao", "goods", "25201019") == (
        "53",
        0.0,
    )  # NT
    assert fr.ipi_for("normal", "venda_producao", "goods", "30049069") == (
        "51",
        0.0,
    )  # 0%


def test_pis_cofins_monofasico_aliquota_zero_e_operacoes():
    # revenda de monofásico: CST 04; fabricante: CST 02 com alíquota concentrada
    assert (
        fr.pis_cofins_for("normal", "venda_terceiros", "goods", "30049069", True)[0]
        == "04"
    )
    assert fr.pis_cofins_for("normal", "venda_producao", "goods", "30049069", True) == (
        "02",
        2.10,
        9.90,
    )
    assert (
        fr.pis_cofins_for("normal", "venda_terceiros", "goods", "87089990", False)[0]
        == "04"
    )
    # prefixo mais específico vence: pasta de dentes (zero) dentro de 3306 (monofásico)
    assert fr.pis_cofins_rule("33061000")["regime"] == "aliquota_zero"
    assert (
        fr.pis_cofins_for("normal", "venda_terceiros", "goods", "33061000", True)[0]
        == "06"
    )
    assert (
        fr.pis_cofins_for("normal", "venda_terceiros", "goods", "07020000", True)[0]
        == "06"
    )
    # demais mercadorias: 01 com alíquota do regime de apuração
    assert fr.pis_cofins_for(
        "normal", "venda_terceiros", "goods", "73181500", True
    ) == ("01", 0.65, 3.0)
    assert fr.pis_cofins_for(
        "normal", "venda_terceiros", "goods", "73181500", False
    ) == ("01", 1.65, 7.6)
    # Simples e operações que não são venda
    assert (
        fr.pis_cofins_for("simples", "venda_terceiros", "goods", "73181500", True)[0]
        == "99"
    )
    assert (
        fr.pis_cofins_for("normal", "transferencia", "goods", "73181500", True)[0]
        == "08"
    )
    assert (
        fr.pis_cofins_for("normal", "bonificacao", "goods", "73181500", True)[0] == "49"
    )
    assert fr.pis_cofins_group("04") == "NT" and fr.pis_cofins_group("02") == "Aliq"


def test_bases_e_vtottrib_coerentes():
    for seed in range(40):
        xml, fv = generate_danfe(seed=seed, profile_overrides={"regime": "normal"})
        root = ET.fromstring(xml)
        ind_final = root.find(f".//{NS}ide/{NS}indFinal").text
        for det, it in zip(root.iter(f"{NS}det"), fv["items"], strict=False):
            if it["kind"] == "service":
                continue
            prod = det.find(f"{NS}prod")
            v_oper = (
                float(prod.find(f"{NS}vProd").text)
                + sum(
                    float(prod.find(f"{NS}{t}").text)
                    if prod.find(f"{NS}{t}") is not None
                    else 0.0
                    for t in ("vFrete", "vSeg", "vOutro")
                )
                - (
                    float(prod.find(f"{NS}vDesc").text)
                    if prod.find(f"{NS}vDesc") is not None
                    else 0.0
                )
            )
            icms = det.find(f"{NS}imposto/{NS}ICMS")[0]
            vbc = icms.find(f"{NS}vBC")
            v_ipi_el = det.find(f".//{NS}IPITrib/{NS}vIPI")
            v_ipi = float(v_ipi_el.text) if v_ipi_el is not None else 0.0
            if vbc is not None and icms.find(f"{NS}pRedBC") is None:
                expected = v_oper + (v_ipi if ind_final == "1" else 0.0)
                assert abs(float(vbc.text) - expected) < 0.02, (seed, it["NCM"])
            # PIS/COFINS sem o ICMS na base
            pis_bc = det.find(f".//{NS}PISAliq/{NS}vBC")
            if pis_bc is not None:
                v_icms_el = icms.find(f"{NS}vICMS")
                v_icms = float(v_icms_el.text) if v_icms_el is not None else 0.0
                assert abs(float(pis_bc.text) - (v_oper - v_icms)) < 0.02
        t = fv["totals"]
        assert 0 < t["vTotTrib"] < t["vNF"]


# --- Fase 5: auditoria por XML e KIE ---------------------------------------------


@pytest.mark.parametrize("seed", range(40))
def test_auditoria_xml_aprova_nfe_gerada(seed):
    from validation.fiscal_xml import audit_nfe_xml

    xml, _ = generate_danfe(
        seed=seed, profile_overrides={"special_items": seed % 2 == 0}
    )
    assert audit_nfe_xml(xml) == []


def test_auditoria_xml_acusa_corrupcoes():
    from validation.fiscal_xml import audit_nfe_xml

    xml, fv = generate_danfe(
        seed=4, profile_overrides={"regime": "normal", "issqn": False}
    )
    it = fv["items"][0]
    assert audit_nfe_xml(xml) == []
    other_scope = {"5": "6", "6": "5"}[it["CFOP"][0]] + it["CFOP"][1:]
    bad_ncm = xml.replace(f"<NCM>{it['NCM']}</NCM>", "<NCM>73189999</NCM>", 1)
    bad_cfop = xml.replace(
        f"<CFOP>{it['CFOP']}</CFOP>", f"<CFOP>{other_scope}</CFOP>", 1
    )
    bad_crt = xml.replace("<CRT>3</CRT>", "<CRT>1</CRT>", 1)
    assert any("NCM vigente" in e for e in audit_nfe_xml(bad_ncm))
    assert any("idDest" in e for e in audit_nfe_xml(bad_cfop))
    assert any("regime" in e for e in audit_nfe_xml(bad_crt))
    assert fiscal_catalog.gtin_check_digit("400638133393") == "1"  # GTIN-13
    assert fiscal_catalog.gtin_check_digit("9638507") == "4"  # GTIN-8 96385074


def test_kie_traz_cest_gtin_e_operacao(monkeypatch):
    from generator.labels.kie import build_kie_danfe

    monkeypatch.setattr(
        fr, "sample_operation", lambda rng, force_sale=False: "devolucao_compra"
    )
    _, fv = generate_danfe(seed=9, profile_overrides={"issqn": False, "n_items": 12})
    kie = build_kie_danfe(fv)
    doc = kie["document"]
    assert doc["operation"] == "devolucao_compra" and doc["purpose"] == "devolucao"
    assert doc["referenced_access_key"] == fv["nfref"]["refNFe"]
    for it_kie, it in zip(kie["items"], fv["items"], strict=False):
        assert it_kie["cest"] == (it.get("CEST") or None)
        assert it_kie["gtin"] == (None if it["cEAN"] == "SEM GTIN" else it["cEAN"])


# --- Histórico de alíquotas, DIFAL, nota de entrada, monofásico no Simples -----


def test_aliquota_modal_conforme_data_de_emissao():
    d = datetime.date
    assert fr.internal_rate("MA", d(2023, 1, 10)) == (18.0, 0.0)
    assert fr.internal_rate("MA", d(2023, 6, 1)) == (20.0, 0.0)
    assert fr.internal_rate("MA", d(2024, 6, 1)) == (22.0, 0.0)
    assert fr.internal_rate("MA", d(2025, 6, 1)) == (23.0, 0.0)
    # RN: majoração temporária em 2023, volta a 18% em 2024, 20% em 2025
    assert [fr.internal_rate("RN", d(y, 6, 1))[0] for y in (2023, 2024, 2025)] == [
        20.0,
        18.0,
        20.0,
    ]
    assert fr.internal_rate("RJ", d(2023, 6, 1)) == (18.0, 2.0)
    assert fr.internal_rate("RJ") == (20.0, 2.0)  # sem data: vigente mais recente
    assert fr.internal_rate("AL", d(2025, 12, 31)) == (19.0, 0.0)


def _force(monkeypatch, operation, pf_interstate=None):
    monkeypatch.setattr(fr, "sample_operation", lambda rng, force_sale=False: operation)
    if pf_interstate is not None:
        monkeypatch.setattr(fr, "pf_interstate_ratio", lambda: pf_interstate)


@pytest.mark.parametrize("regime", ["normal", "simples"])
def test_difal_venda_interestadual_a_pessoa_fisica(monkeypatch, regime):
    from validation.fiscal_xml import audit_nfe_xml

    _force(monkeypatch, "venda_terceiros", pf_interstate=1.0)
    found = False
    for seed in range(30):
        overrides = {
            "regime": regime,
            "dest_pj": False,
            "issqn": False,
            "special_items": False,
        }
        xml, fv = generate_danfe(seed=seed, profile_overrides=overrides)
        if fv["dest_endereco"]["uf"] == fv["emit_endereco"]["uf"]:
            continue  # sorteio de UF pode coincidir
        found = True
        root = ET.fromstring(xml)
        assert root.find(f".//{NS}ide/{NS}idDest").text == "2"
        assert {it["CFOP"] for it in fv["items"]} <= {"6107", "6108"}
        has_group = root.find(f".//{NS}ICMSUFDest") is not None
        if regime == "normal":
            assert has_group
            uf_dest = root.find(f".//{NS}ICMSUFDest")
            p_dest = float(uf_dest.find(f"{NS}pICMSUFDest").text)
            p_inter = float(uf_dest.find(f"{NS}pICMSInter").text)
            assert p_inter in (4.0, 7.0, 12.0) and p_dest > p_inter
            assert root.find(f".//{NS}ICMSTot/{NS}vICMSUFDest") is not None
        else:
            assert not has_group  # Simples dispensado (ADI 5464)
        assert audit_nfe_xml(xml) == []
        assert validate_field_values("danfe", fv) == []
    assert found


def test_nota_de_entrada_devolucao_de_venda(monkeypatch):
    _force(monkeypatch, "devolucao_venda")
    xml, fv = generate_danfe(seed=12, profile_overrides={"issqn": False})
    root = ET.fromstring(xml)
    ide = root.find(f".//{NS}ide")
    assert ide.find(f"{NS}tpNF").text == "0"
    assert ide.find(f"{NS}finNFe").text == "4"
    # NF-e de venda referenciada é do próprio emitente
    assert ide.find(f"{NS}NFref/{NS}refNFe").text[6:20] == fv["emit_cnpj"]
    first = "2" if ide.find(f"{NS}idDest").text == "2" else "1"
    assert all(it["CFOP"][0] == first for it in fv["items"])
    assert {it["_cst_pis_cofins"] for it in fv["items"]} == {"98"}
    assert root.find(f".//{NS}pag/{NS}detPag/{NS}tPag").text == "90"
    assert root.find(f".//{NS}cobr") is None
    assert "NF-e de venda" in fv["infCpl"]


def test_combustivel_no_simples_usa_cst_61(monkeypatch):
    from validation.fiscal_xml import audit_nfe_xml

    _force(monkeypatch, "venda_terceiros", pf_interstate=0.0)
    seen = False
    for seed in range(60):
        overrides = {"regime": "simples", "special_items": True, "issqn": False}
        xml, fv = generate_danfe(seed=seed, profile_overrides=overrides)
        for it in fv["items"]:
            if it["kind"] == "anp":
                assert it["CST"] in ("61", "500")  # 500 antes do monofásico
                seen = seen or it["CST"] == "61"
        assert audit_nfe_xml(xml) == []
    assert seen
    assert "61" in fr.allowed_csts("5656", "simples")


@pytest.mark.parametrize(
    "operation", ["transferencia", "bonificacao", "devolucao_compra"]
)
def test_fora_de_venda_sem_cobranca(monkeypatch, operation):
    _force(monkeypatch, operation)
    xml, fv = generate_danfe(seed=3, profile_overrides={"cobr": True, "issqn": False})
    root = ET.fromstring(xml)
    assert root.find(f".//{NS}cobr") is None
    assert root.find(f".//{NS}detPag/{NS}tPag").text == "90"
    assert root.find(f".//{NS}detPag/{NS}vPag").text == "0.00"
    assert fv["cobr"]["dups"] == []


def test_all_inclui_todos_os_tipos_registrados():
    from pipeline.config import RunConfig
    from pipeline.registry import DOCTYPES

    assert RunConfig().doctypes == list(DOCTYPES)
    assert "nfse_legado" in RunConfig().doctypes


@pytest.mark.parametrize("seed", range(10))
def test_preset_de_erp_define_campos_dependentes(seed):
    _, fv = generate_danfe(seed=seed, erp_preset="galago")
    prof = fv["_profile"]
    assert prof["erp_style"] == "galago" and prof["issqn"] and prof["font_helvetica"]
    assert prof["vertical_block_labels"]
    assert any(it["kind"] == "service" for it in fv["items"])
    _, fv = generate_danfe(seed=seed, erp_preset="xpert")
    assert fv["_profile"]["font_helvetica"] is False
