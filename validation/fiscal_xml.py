"""Auditoria fiscal de uma NF-e a partir do XML (lote já gerado).

Aplica, item a item, as mesmas regras do gerador (`generator.fiscal_rules`
e as tabelas de generator/data/): NCM vigente, CEST que alcança o NCM,
CFOP conhecido e no âmbito de `idDest`, CST/CSOSN do regime (`CRT`) e
permitido pela matriz do CFOP, ST só com CEST, IPI conforme a TIPI,
PIS/COFINS conforme o NCM e a operação, e DV do GTIN. A operação do
documento é deduzida do CFOP dos itens de mercadoria.
"""

import xml.etree.ElementTree as ET

from generator import fiscal_catalog, fiscal_rules

NS = "{http://www.portalfiscal.inf.br/nfe}"


def _text(el, path):
    found = el.find(path) if el is not None else None
    return found.text if found is not None else None


def _regime(crt: str) -> str:
    return {"3": "normal", "1": "simples", "4": "mei"}.get(crt, "normal")


def audit_nfe_xml(xml: str | bytes) -> list[str]:
    root = ET.fromstring(xml)
    inf = root.find(f".//{NS}infNFe")
    if inf is None:
        return ["sem infNFe"]
    errors = []
    regime = _regime(_text(inf, f"{NS}emit/{NS}CRT"))
    id_dest = _text(inf, f"{NS}ide/{NS}idDest")
    tp_nf = _text(inf, f"{NS}ide/{NS}tpNF") or "1"
    # 1º dígito do CFOP: saída 5/6/7, entrada 1/2/3 (interno/interestadual/exterior)
    first = {"1": "5", "0": "1"}[tp_nf]
    scope = str(int(first) + {"1": 0, "2": 1, "3": 2}.get(id_dest, 0))
    fin_nfe = _text(inf, f"{NS}ide/{NS}finNFe")
    nao_contribuinte = _text(inf, f"{NS}dest/{NS}indIEDest") == "9"
    difal = id_dest == "2" and nao_contribuinte and tp_nf == "1"
    leaves = set(fiscal_catalog.ncm_leaves())
    cests = fiscal_catalog.cest_by_ncm()
    cfops = fiscal_rules.cfop_table()

    dets = inf.findall(f"{NS}det")
    operations = {
        cfops[_text(d, f"{NS}prod/{NS}CFOP")]["operacao"]
        for d in dets
        if _text(d, f"{NS}prod/{NS}CFOP") in cfops
    } - {"servico"}
    if len(operations) > 1:
        errors.append(
            f"CFOPs de operações diferentes na mesma nota: {sorted(operations)}"
        )
    operation = next(iter(operations), "venda_terceiros")

    if fin_nfe == "4" and inf.find(f"{NS}ide/{NS}NFref") is None:
        errors.append("finNFe=4 (devolução) sem NFref")
    if operation in fiscal_rules.DEVOLUCOES and fin_nfe != "4":
        errors.append("CFOP de devolução com finNFe diferente de 4")
    if fiscal_rules.tp_nf(operation) != tp_nf:
        errors.append(f"tpNF={tp_nf} incompatível com CFOPs de {operation}")
    t_pag = _text(inf, f"{NS}pag/{NS}detPag/{NS}tPag")
    has_billing = t_pag != "90" or inf.find(f"{NS}cobr") is not None
    if operation not in fiscal_rules.SALE_OPERATIONS and has_billing:
        errors.append(f"{operation} com cobrança/pagamento (esperado tPag=90)")

    for det in dets:
        n = det.get("nItem")
        prod = det.find(f"{NS}prod")
        ncm, cfop = _text(prod, f"{NS}NCM"), _text(prod, f"{NS}CFOP")
        cest = _text(prod, f"{NS}CEST")
        p = f"item {n}"
        row = cfops.get(cfop)
        if row is None:
            errors.append(f"{p}: CFOP {cfop} fora da tabela")
            continue
        if cfop[0] != scope:
            errors.append(f"{p}: CFOP {cfop} incompatível com idDest={id_dest}")

        ean = _text(prod, f"{NS}cEAN")
        if (
            ean
            and ean != "SEM GTIN"
            and fiscal_catalog.gtin_check_digit(ean[:-1]) != ean[-1]
        ):
            errors.append(f"{p}: GTIN {ean} com DV inválido")

        imposto = det.find(f"{NS}imposto")
        if row["grupo"] == "5933":
            if ncm != "00" or imposto.find(f"{NS}ICMS") is not None:
                errors.append(f"{p}: serviço com NCM {ncm} ou grupo de ICMS")
            continue
        if ncm not in leaves:
            errors.append(f"{p}: NCM {ncm} não existe na NCM vigente")
            continue
        if cest and cest not in cests.get(ncm, ()):
            errors.append(f"{p}: CEST {cest} não alcança o NCM {ncm}")

        icms = imposto.find(f"{NS}ICMS")[0]
        cst = _text(icms, f"{NS}CSOSN") or _text(icms, f"{NS}CST")
        monofasico = cst in fiscal_rules.MONOFASICO_CSTS  # vale para todo regime
        if not monofasico and (len(cst) == 3) != (regime != "normal"):
            errors.append(f"{p}: {cst} incompatível com o regime {regime}")
        elif cst not in fiscal_rules.allowed_csts(row["grupo"], regime):
            errors.append(f"{p}: CST/CSOSN {cst} não permitido no CFOP {cfop}")
        if difal:
            # venda interestadual a não contribuinte (EC 87/2015)
            if cfop not in ("6107", "6108", "6656"):
                errors.append(
                    f"{p}: venda interestadual a não contribuinte com CFOP {cfop}"
                )
            uf_dest = imposto.find(f"{NS}ICMSUFDest")
            v_bc = float(_text(icms, f"{NS}vBC") or 0)
            if regime == "normal" and v_bc > 0 and uf_dest is None:
                errors.append(f"{p}: sem grupo ICMSUFDest (partilha/DIFAL)")
            if regime != "normal" and uf_dest is not None:
                errors.append(f"{p}: ICMSUFDest em emissor do Simples (ADI 5464)")
        if fiscal_rules.CST_ST_CLASS.get(cst, "sem") != "sem" and not cest:
            errors.append(f"{p}: CST {cst} de ST/monofásico sem CEST")

        kind = "anp" if prod.find(f"{NS}comb") is not None else "goods"
        ipi = fiscal_rules.ipi_for(regime, operation, kind, ncm)
        ipi_el = imposto.find(f"{NS}IPI")
        ipi_cst = _text(ipi_el, f".//{NS}CST") if ipi_el is not None else None
        expected_ipi = ipi[0] if ipi else None
        if expected_ipi != ipi_cst:
            errors.append(
                f"{p}: IPI {ipi_cst!r}, esperado {expected_ipi!r} (TIPI/operação)"
            )

        pis_cst = _text(imposto, f"{NS}PIS//{NS}CST")
        expected = {
            fiscal_rules.pis_cofins_for(regime, operation, kind, ncm, c)[0]
            for c in (True, False)
        }
        if pis_cst not in expected:
            errors.append(f"{p}: CST de PIS {pis_cst}, esperado {sorted(expected)}")
        if _text(imposto, f"{NS}COFINS//{NS}CST") != pis_cst:
            errors.append(f"{p}: CST de COFINS difere do de PIS")
    return errors
