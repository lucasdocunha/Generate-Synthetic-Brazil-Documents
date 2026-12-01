"""Adaptador do DANFE (PLANO_GERADOR.md secao 6.4).

Gera um XML de NF-e 4.00 sintético a partir do template MAXIMAL tpl_002:
sorteia um perfil estrutural (`generator/nfe_profile.py`), poda os blocos
ausentes e preenche o resto de forma internamente consistente. Expõe
generate_danfe(seed) -> (xml_str, field_values), o contrato do pipeline.

Eixos de variação (pesos em generator/schemas/danfe.yaml, seção `profiles`):
- operação do documento (venda de terceiros/produção, transferência,
  devolução de compra, devolução de venda como nota de entrada, bonificação,
  remessa para conserto): define natOp, finNFe, tpNF, o destinatário, o CFOP
  dos itens e o pagamento (`generator.fiscal_rules`); venda interestadual a
  pessoa física leva a partilha do ICMS (DIFAL) no regime normal;
- regime tributário: normal (CST), Simples Nacional e MEI (CSOSN). O CST de
  cada item sai da matriz CFOP x regime (generator/data/cfop_cst.csv); ST só
  para NCM com CEST, ICMS monofásico (CST 61) para combustível;
- mercadorias: NCM vigente da tabela oficial, com descrição, unidade e GTIN
  derivados dele (`generator.fiscal_catalog`);
- partes opcionais: destinatário PF/PJ, transportadora/veículo/volumes,
  cobrança com duplicatas, retirada, entrega, frete/seguro/outros/desconto;
- extras: itens ANP (<comb>) e ANVISA (<med> + <rastro>), itens de serviço
  (ISSQN + ISSQNtot), IBS/CBS (reforma tributária), infAdProd, infCpl,
  envelope nfeProc/protNFe, nº de itens de cauda longa (multipágina);
- config do renderer (`field_values["_render"]`, convertido em DanfeConfig
  por `render_kwargs`): paisagem, canhoto, fonte, casas decimais etc.

CNPJs (emitente, destinatário PJ, transportadora, retirada/entrega) podem
ser alfanuméricos (IN RFB 2.229/2024) com fração `cnpj_alnum_ratio`; a chave
de acesso herda as letras do CNPJ do emitente (posições 7-20).

Regras anti-validade inalteradas: tpAmb=2 sempre, DVs corrompidos, cUF da
chave = "00" (PLANO_GERADOR.md secao 9).
"""

import datetime
import random
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml
from faker import Faker

from generator import code_tables, fake_data, fiscal_catalog, fiscal_rules, xml_builder
from generator.nfe_profile import sample_profile

_SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "danfe.yaml"
_TEMPLATE_PATH = (
    Path(__file__).resolve().parent
    / "templates"
    / "danfe"
    / "v1"
    / "tpl_002"
    / "source.xml"
)

with open(_SCHEMA_PATH, encoding="utf8") as _f:
    _SCHEMA = yaml.safe_load(_f)

_NS = _SCHEMA["namespace"]
ET.register_namespace("", _NS)

TEMPLATE_ID = "tpl_002"

def _money(v: float) -> str:
    return f"{v:.2f}"


def _r2(v: float) -> float:
    return round(v + 1e-9, 2)


# --------------------------------------------------------------------------
# Partes (emitente, destinatário, locais, transportadora)
# --------------------------------------------------------------------------


def _party_doc(rng, alnum_ratio, pj: bool):
    if pj:
        doc = fake_data.cnpj(rng, alnum_ratio=alnum_ratio)
        return doc, "cnpj"
    return fake_data.cpf(rng), "cpf"


def _doc_format(doc: str, doc_type: str) -> str:
    if doc_type == "cpf":
        return "cpf"
    return "cnpj_alnum" if fake_data.is_alnum_cnpj(doc) else "cnpj_numeric"


def _set_doc(el, ns, doc, doc_type):
    """Mantém só CNPJ ou CPF num elemento que tem os dois no template."""
    keep, drop = ("CNPJ", "CPF") if doc_type == "cnpj" else ("CPF", "CNPJ")
    target = el.find(f"{{{ns}}}{keep}")
    other = el.find(f"{{{ns}}}{drop}")
    if target is None:
        # template só tem a outra tag: renomeia in-place, preservando a posição
        other.tag = f"{{{ns}}}{keep}"
        target = other
    elif other is not None:
        el.remove(other)
    target.text = doc


def _fill_emit(root, ns, rng, faker, profile, alnum_ratio):
    emit = xml_builder.find_one(root, "infNFe/emit", ns)
    cnpj = fake_data.cnpj(rng, alnum_ratio=alnum_ratio)
    if profile.regime == "mei":
        nome = f"{fake_data.person_name(rng, faker).upper()} {fake_data.cpf(rng)}"
        fantasia = fake_data.company_name(rng, faker)
    else:
        nome = fake_data.company_name(rng, faker)
        fantasia = fake_data.company_name(rng, faker)
    endereco = fake_data.address(rng, faker)
    ie = fake_data.ie_stub(rng)
    fone = fake_data.phone_number(rng, mobile=rng.random() < 0.5)

    xml_builder.set_text(emit, "CNPJ", ns, cnpj)
    xml_builder.set_text(emit, "xNome", ns, nome)
    xml_builder.set_text(emit, "xFant", ns, fantasia)
    xml_builder.set_text(emit, "IE", ns, ie)
    xml_builder.set_text(emit, "CRT", ns, profile.crt)
    _set_address(emit, "enderEmit", ns, endereco)
    xml_builder.set_text(emit, "enderEmit/fone", ns, fone)
    return {
        "emit_cnpj": cnpj,
        "emit_xNome": nome,
        "emit_xFant": fantasia,
        "emit_IE": ie,
        "emit_endereco": endereco,
        "emit_fone": fone,
    }


def _set_address(parent, base, ns, addr):
    prefix = f"{base}/" if base else ""
    xml_builder.set_text(parent, f"{prefix}xLgr", ns, addr["street"])
    xml_builder.set_text(parent, f"{prefix}nro", ns, addr["number"])
    if addr["complement"]:
        xml_builder.set_text(parent, f"{prefix}xCpl", ns, addr["complement"])
    else:
        xml_builder.remove(parent, f"{prefix}xCpl", ns)
    xml_builder.set_text(parent, f"{prefix}xBairro", ns, addr["neighborhood"])
    xml_builder.set_text(parent, f"{prefix}cMun", ns, addr["municipality_code"])
    xml_builder.set_text(parent, f"{prefix}xMun", ns, addr["municipality_name"])
    xml_builder.set_text(parent, f"{prefix}UF", ns, addr["uf"])
    xml_builder.set_text(parent, f"{prefix}CEP", ns, addr["cep"])


def _fill_dest(root, ns, rng, faker, alnum_ratio, emit, operation, dest_pj):
    """Destinatário coerente com a operação.

    - transferência: outro estabelecimento do emitente (mesma raiz de CNPJ e
      mesma razão social);
    - devolução, bonificação e remessa para conserto: sempre PJ contribuinte;
    - pessoa física: na UF do emitente, exceto parte das vendas, que vão para
      outra UF como venda a não contribuinte (CFOP 6107/6108, DIFAL);
    - devolução de venda (nota de entrada): o cliente que devolve, PF ou PJ.
    """
    emit_uf = emit["emit_endereco"]["uf"]
    dest = xml_builder.find_one(root, "infNFe/dest", ns)
    if operation == "transferencia":
        doc, doc_type = fake_data.cnpj_branch(rng, emit["emit_cnpj"]), "cnpj"
    else:
        doc, doc_type = _party_doc(rng, alnum_ratio, pj=dest_pj)
    _set_doc(dest, ns, doc, doc_type)

    if doc_type == "cnpj":
        nome = (
            emit["emit_xNome"]
            if operation == "transferencia"
            else fake_data.company_name(rng, faker)
        )
        ie = fake_data.ie_stub(rng)
        xml_builder.set_text(dest, "indIEDest", ns, "1")
        xml_builder.set_text(dest, "IE", ns, ie)
    else:
        nome = fake_data.person_name(rng, faker)
        ie = ""
        xml_builder.set_text(dest, "indIEDest", ns, "9")
        xml_builder.remove(dest, "IE", ns)

    # PJ: ~70% dentro do mesmo estado (operação interna, CFOP 5xxx). PF: na
    # mesma UF, exceto venda interestadual a não contribuinte (CFOP 6107/6108,
    # com partilha do ICMS/DIFAL), na taxa `icms.pf_interestadual`.
    endereco = fake_data.address(rng, faker)
    if doc_type == "cpf":
        pf_other_uf = (
            operation in fiscal_rules.SALE_OPERATIONS
            and rng.random() < fiscal_rules.pf_interstate_ratio()
        )
        same_uf_draw = not pf_other_uf
    else:
        same_uf_draw = rng.random() < 0.7
    if same_uf_draw:
        same_uf = [m for m in fake_data.load_municipios() if m[2] == emit_uf]
        if same_uf:
            cod, mun, uf = rng.choice(same_uf)
            endereco.update(municipality_code=cod, municipality_name=mun, uf=uf)
    fone = fake_data.phone_number(rng, mobile=rng.random() < 0.6)
    _set_address(dest, "enderDest", ns, endereco)
    xml_builder.set_text(dest, "enderDest/fone", ns, fone)
    xml_builder.set_text(dest, "xNome", ns, nome)

    email = fake_data.email(faker) if rng.random() < 0.7 else ""
    if email:
        xml_builder.set_text(dest, "email", ns, email)
    else:
        xml_builder.remove(dest, "email", ns)

    return {
        "dest_doc": doc,
        "dest_doc_type": doc_type,
        "dest_xNome": nome,
        "dest_IE": ie,
        "dest_endereco": endereco,
        "dest_email": email,
        "dest_fone": fone,
    }


def _fill_location(root, ns, rng, faker, tag, alnum_ratio):
    el = xml_builder.find_one(root, f"infNFe/{tag}", ns)
    doc, doc_type = _party_doc(rng, alnum_ratio, pj=rng.random() < 0.85)
    _set_doc(el, ns, doc, doc_type)
    nome = (
        fake_data.company_name(rng, faker)
        if doc_type == "cnpj"
        else fake_data.person_name(rng, faker)
    )
    endereco = fake_data.address(rng, faker)
    fone = fake_data.phone_number(rng, mobile=False)
    ie = fake_data.ie_stub(rng) if doc_type == "cnpj" else ""
    xml_builder.set_text(el, "xNome", ns, nome)
    _set_address(el, "", ns, endereco)
    xml_builder.set_text(el, "fone", ns, fone)
    if ie:
        xml_builder.set_text(el, "IE", ns, ie)
    else:
        xml_builder.remove(el, "IE", ns)
    return {
        "doc": doc,
        "doc_type": doc_type,
        "xNome": nome,
        "endereco": endereco,
        "fone": fone,
        "IE": ie,
    }


def _placa(rng):
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    return (
        "".join(rng.choice(letters) for _ in range(3))
        + str(rng.randint(0, 9))
        + rng.choice(letters)
        + f"{rng.randint(0, 99):02d}"
    )


def _fill_transp(root, ns, rng, faker, profile, alnum_ratio, peso_base):
    transp = xml_builder.find_one(root, "infNFe/transp", ns)
    if not profile.transporta:
        xml_builder.set_text(transp, "modFrete", ns, "9")
        for tag in ("transporta", "veicTransp", "vol"):
            xml_builder.remove(transp, tag, ns)
        return None

    mod_frete = rng.choices(["0", "1", "2"], weights=[0.6, 0.3, 0.1], k=1)[0]
    xml_builder.set_text(transp, "modFrete", ns, mod_frete)

    t = xml_builder.find_one(transp, "transporta", ns)
    doc, doc_type = _party_doc(rng, alnum_ratio, pj=rng.random() < 0.85)
    _set_doc(t, ns, doc, doc_type)
    if doc_type == "cnpj":
        nome = f"Transportes {faker.last_name()} {rng.choice(['LTDA', 'EIRELI', 'S.A.', 'ME'])}"
        ie = fake_data.ie_stub(rng)
        xml_builder.set_text(t, "IE", ns, ie)
    else:
        nome = fake_data.person_name(rng, faker)
        ie = ""
        xml_builder.remove(t, "IE", ns)
    addr = fake_data.address(rng, faker)
    x_ender = f"{addr['street']}, {addr['number']}"
    xml_builder.set_text(t, "xNome", ns, nome)
    xml_builder.set_text(t, "xEnder", ns, x_ender)
    xml_builder.set_text(t, "xMun", ns, addr["municipality_name"])
    xml_builder.set_text(t, "UF", ns, addr["uf"])

    veiculo = None
    if profile.veiculo:
        veiculo = {
            "placa": _placa(rng),
            "UF": addr["uf"],
            "RNTC": f"{rng.randint(0, 99999999):08d}",
        }
        xml_builder.set_text(transp, "veicTransp/placa", ns, veiculo["placa"])
        xml_builder.set_text(transp, "veicTransp/UF", ns, veiculo["UF"])
        xml_builder.set_text(transp, "veicTransp/RNTC", ns, veiculo["RNTC"])
    else:
        xml_builder.remove(transp, "veicTransp", ns)

    peso_l = round(max(0.1, peso_base * rng.uniform(0.8, 1.2)), 3)
    peso_b = round(peso_l * rng.uniform(1.0, 1.15), 3)
    vol = {
        "qVol": str(rng.randint(1, 300)),
        "esp": rng.choice(code_tables.ESPECIES_VOLUME),
        "marca": faker.last_name().upper() if rng.random() < 0.5 else "",
        "nVol": str(rng.randint(1, 9999)) if rng.random() < 0.5 else "",
        "pesoL": f"{peso_l:.3f}",
        "pesoB": f"{peso_b:.3f}",
    }
    for k, v in vol.items():
        if v:
            xml_builder.set_text(transp, f"vol/{k}", ns, v)
        else:
            xml_builder.remove(transp, f"vol/{k}", ns)

    return {
        "modFrete": mod_frete,
        "doc": doc,
        "doc_type": doc_type,
        "xNome": nome,
        "IE": ie,
        "xEnder": x_ender,
        "xMun": addr["municipality_name"],
        "UF": addr["uf"],
        "veiculo": veiculo,
        "vol": vol,
    }


# --------------------------------------------------------------------------
# Itens e impostos
# --------------------------------------------------------------------------


def _pick_special(rng, profile, ctx, force_service=False):
    """Item especial (serviço, combustível ANP ou medicamento ANVISA) ou None.

    Só em vendas. Combustível só em venda de terceiros, no regime normal ou
    no Simples (CST 61 vale para os dois, NT 2023.001), e não na venda
    interestadual a pessoa física.
    """
    operation = ctx["operation"]
    if operation not in fiscal_rules.SALE_OPERATIONS:
        return None
    specials = code_tables.SPECIAL_PRODUCT_CATEGORIES
    if force_service or (profile.issqn and rng.random() < 0.4):
        name = rng.choice([k for k, v in specials.items() if v["kind"] == "service"])
        return name, specials[name]
    if profile.special_items and rng.random() < 0.4:
        kinds = ("anvisa",)
        if (
            operation == "venda_terceiros"
            and profile.regime in ("normal", "simples")
            and not ctx["difal"]
        ):
            kinds = ("anp", "anvisa")
        name = rng.choice([k for k, v in specials.items() if v["kind"] in kinds])
        return name, specials[name]
    return None


def _make_special_item(rng, name, cat):
    kind = cat["kind"]
    variant = rng.choice(cat["variants"])
    xprod = f"{name} {variant['label']}"
    if kind == "anp":
        qtd = round(rng.uniform(100, 15000), 4)
        preco = round(rng.uniform(4.5, 7.5), 4)
    elif kind == "service":
        qtd = float(rng.randint(1, 10))
        preco = round(rng.uniform(80, 5000), 2)
    else:
        qtd = float(rng.randint(1, 100))
        preco = round(rng.uniform(5, 120), 2)
    gtin = fiscal_catalog.gtin13(rng) if kind == "anvisa" else "SEM GTIN"
    return {
        "kind": kind,
        "xProd": xprod,
        "NCM": cat["ncm"],
        "uCom": cat["unit"],
        "cEAN": gtin,
        "_qtd": qtd,
        "_preco_unit": preco,
        "cListServ": cat.get("cListServ"),
        "anp": variant.get("anp"),
        "_cest": variant.get("cest"),
    }


def _make_goods_item(rng):
    """Mercadoria comum: NCM vigente do catálogo oficial e campos derivados dele."""
    ncm = fiscal_catalog.sample_ncm(rng)
    unit, preco, categoria = fiscal_catalog.unit_and_price(ncm, rng)
    qtd = fiscal_catalog.quantity_for(unit, preco, rng)
    return {
        "kind": "goods",
        "_categoria": categoria,
        "xProd": fiscal_catalog.describe(ncm, rng),
        "NCM": ncm,
        "uCom": unit,
        "cEAN": fiscal_catalog.gtin_for(unit, rng),
        "_qtd": qtd,
        "_preco_unit": preco,
        "cListServ": None,
        "anp": None,
    }


def _apply_icms_rules(rng, profile, item, ctx):
    """CEST, modo de ST, CFOP, origem e CST/CSOSN do item (fiscal_rules)."""
    kind, ncm = item["kind"], item["NCM"]
    cests = fiscal_catalog.cest_by_ncm().get(ncm, ())
    cest = item.pop("_cest", None) or (rng.choice(cests) if cests else None)
    st_mode = fiscal_rules.st_mode_for(
        rng,
        ctx["operation"],
        profile.regime,
        kind,
        bool(cests),
        ncm,
        ctx["emissao"].date(),
        difal=ctx["difal"],
    )
    group = fiscal_rules.cfop_group_for(ctx["operation"], st_mode, kind)
    item["CFOP"] = fiscal_rules.cfop_for(group, ctx["interstate"], ctx["contribuinte"])
    item["CEST"] = cest
    item["_st_mode"] = st_mode
    item["_cfop_group"] = group
    if kind == "service":
        item["orig"], item["CST"] = "", ""
        return
    if kind in ("anp", "anvisa"):
        item["orig"] = "0"
    else:
        item["orig"] = rng.choices(
            ["0", "1", "2", "5"], weights=[0.8, 0.08, 0.08, 0.04], k=1
        )[0]
    item["CST"] = fiscal_rules.pick_cst(
        rng,
        group,
        profile.regime,
        st_mode,
        fiscal_rules.ncm_status(ncm),
        ctx["contribuinte"],
    )


def _make_item(rng, profile, ctx, force_service=False):
    special = _pick_special(rng, profile, ctx, force_service)
    item = _make_special_item(rng, *special) if special else _make_goods_item(rng)
    _apply_icms_rules(rng, profile, item, ctx)

    qtd, preco = item["_qtd"], item["_preco_unit"]
    v_prod = _r2(qtd * preco)
    plain = fiscal_catalog._strip_accents(item["xProd"]).upper()
    letters = re.sub(r"[^A-Z]", "", plain)
    item.update(
        {
            "cProd": rng.choice(
                [
                    f"SKU{rng.randint(1000, 99999)}",
                    f"{rng.randint(100000, 9999999)}",
                    f"{(letters or 'PRD')[:3]}-{rng.randint(100, 999)}",
                ]
            ),
            "_v_prod": v_prod,
            "qCom": f"{qtd:.4f}",
            "vUnCom": f"{preco:.10f}",
            "vProd": _money(v_prod),
        }
    )
    return item


def _apportion(total: float, weights):
    """Rateia `total` proporcionalmente aos pesos, fechando centavos no último."""
    s = sum(weights) or 1.0
    parts = [_r2(total * w / s) for w in weights]
    if parts:
        parts[-1] = _r2(total - sum(parts[:-1]))
    return parts


def _st_fields(rng, base, v_icms_proprio, p_dest):
    """Campos de ICMS-ST por MVA (modBCST=4) e o valor do imposto retido."""
    mva = rng.choice([30.0, 35.0, 40.0, 50.32, 71.78])
    v_bcst = _r2(base * (1 + mva / 100))
    v_st = max(0.0, _r2(v_bcst * p_dest / 100 - v_icms_proprio))
    pairs = [
        ("modBCST", "4"),
        ("pMVAST", f"{mva:.4f}"),
        ("vBCST", _money(v_bcst)),
        ("pICMSST", f"{p_dest:.4f}"),
        ("vICMSST", _money(v_st)),
    ]
    return pairs, v_bcst, v_st


def _st_retido_fields(rng, base, p_st):
    """Campos de ST retida anteriormente (CST 60 / CSOSN 500) e o valor retido.

    A base retida estima o preço de venda ao consumidor (base × 1,2 a 1,6);
    o ICMS do substituto é o da operação anterior, sobre o preço de entrada.
    """
    v_bc_ret = _r2(base * rng.uniform(1.2, 1.6))
    v_substituto = _r2(v_bc_ret / rng.uniform(1.3, 1.7) * p_st / 100)
    v_st_ret = max(0.0, _r2(v_bc_ret * p_st / 100 - v_substituto))
    pairs = [
        ("vBCSTRet", _money(v_bc_ret)),
        ("pST", f"{p_st:.4f}"),
        ("vICMSSubstituto", _money(v_substituto)),
        ("vICMSSTRet", _money(v_st_ret)),
    ]
    return pairs, v_st_ret


def _build_icms(imposto, ns, rng, profile, item, ctx, v_oper, v_ipi):
    """Grupo <ICMS> do CST/CSOSN já escolhido pela matriz (fiscal_rules).

    Alíquota própria: interna modal da UF do emitente (com FCP no RJ) ou
    interestadual 4/7/12%. ICMS-ST com a alíquota interna da UF de destino.
    Bases: valor da operação (`v_oper`: produto + frete + seguro + outras −
    desconto), mais o IPI quando o destinatário é consumidor final; a base
    do ST sempre inclui o IPI. Retorna os valores numéricos para os totais.
    """
    icms = xml_builder.sub(imposto, "ICMS", ns)
    orig, cst, v_prod = item["orig"], item["CST"], item["_v_prod"]
    base_icms = _r2(v_oper + (v_ipi if ctx["ind_final"] == "1" else 0.0))
    base_st = _r2(v_oper + v_ipi)
    emit_uf, dest_uf = ctx["emit_uf"], ctx["dest_uf"]
    day = ctx["emissao"].date()
    p_icms, p_fcp = fiscal_rules.icms_rates(emit_uf, dest_uf, orig, day)
    p_dest = fiscal_rules.internal_rate(dest_uf, day)[0]
    p_emit = fiscal_rules.internal_rate(emit_uf, day)[0]
    out = {
        "orig": orig,
        "cst": cst,
        "vBC": 0.0,
        "pICMS": 0.0,
        "vICMS": 0.0,
        "vFCP": 0.0,
        "vBCST": 0.0,
        "vST": 0.0,
        "qBCMonoRet": 0.0,
        "vICMSMonoRet": 0.0,
        "vICMSSTRet": 0.0,
    }

    # Simples/MEI usam CSOSN, exceto os CSTs do monofásico de combustíveis
    # (NT 2023.001, exceção da regra N12-20), que seguem o grupo ICMS61.
    if profile.regime in ("simples", "mei") and cst not in fiscal_rules.MONOFASICO_CSTS:
        grp = code_tables.CSOSN_GROUPS[cst]
        g = xml_builder.sub(icms, grp["tag"], ns)
        xml_builder.sub_fields(g, ns, [("orig", orig), ("CSOSN", cst)])
        credit = []
        if grp["credit"]:
            p_cred = rng.choice([1.25, 1.86, 2.56, 3.95])
            credit = [
                ("pCredSN", f"{p_cred:.4f}"),
                ("vCredICMSSN", _money(_r2(v_prod * p_cred / 100))),
            ]
        if grp.get("st"):
            # ICMS próprio só como dedução do ST; o Simples não o destaca
            v_proprio = _r2(base_icms * p_icms / 100)
            pairs, v_bcst, v_st = _st_fields(rng, base_st, v_proprio, p_dest)
            xml_builder.sub_fields(g, ns, pairs)
            out.update(vBCST=v_bcst, vST=v_st)
        if cst == "500":
            pairs, v_ret = _st_retido_fields(rng, base_st, p_emit)
            xml_builder.sub_fields(g, ns, pairs)
            out["vICMSSTRet"] = v_ret
        elif cst == "900":
            v = _r2(base_icms * p_icms / 100)
            xml_builder.sub_fields(
                g,
                ns,
                [
                    ("modBC", "3"),
                    ("vBC", _money(base_icms)),
                    ("pICMS", f"{p_icms:.4f}"),
                    ("vICMS", _money(v)),
                ],
            )
            out.update(vBC=base_icms, pICMS=p_icms, vICMS=v)
        xml_builder.sub_fields(g, ns, credit)
        return out

    grp = code_tables.ICMS_CST_GROUPS[cst]
    g = xml_builder.sub(icms, grp["tag"], ns)
    xml_builder.sub_fields(g, ns, [("orig", orig), ("CST", cst)])

    if cst == "61":
        product = fiscal_rules.fuel_product(item["NCM"])
        rate = fiscal_rules.ad_rem(product, ctx["emissao"].date())
        q = item["_qtd"]
        v_mono = _r2(q * rate)
        xml_builder.sub_fields(
            g,
            ns,
            [
                ("qBCMonoRet", f"{q:.4f}"),
                ("adRemICMSRet", f"{rate:.4f}"),
                ("vICMSMonoRet", _money(v_mono)),
            ],
        )
        out.update(qBCMonoRet=q, vICMSMonoRet=v_mono)
        return out
    if cst == "60":
        pairs, v_ret = _st_retido_fields(rng, base_st, p_emit)
        xml_builder.sub_fields(g, ns, pairs)
        out["vICMSSTRet"] = v_ret
        return out
    if not grp["bc"]:  # 40, 41, 50: sem destaque
        return out

    p_red = rng.choice([30.0, 41.67, 51.11, 61.11]) if grp["red"] else 0.0
    v_bc = _r2(base_icms * (1 - p_red / 100))
    v_icms = _r2(v_bc * p_icms / 100)
    v_fcp = _r2(v_bc * p_fcp / 100)
    pairs = [("modBC", "3")]
    if grp["red"]:
        pairs.append(("pRedBC", f"{p_red:.4f}"))
    pairs += [
        ("vBC", _money(v_bc)),
        ("pICMS", f"{p_icms:.4f}"),
        ("vICMS", _money(v_icms)),
    ]
    if p_fcp:
        if cst != "00":
            pairs.append(("vBCFCP", _money(v_bc)))
        pairs += [("pFCP", f"{p_fcp:.4f}"), ("vFCP", _money(v_fcp))]
    xml_builder.sub_fields(g, ns, pairs)
    out.update(vBC=v_bc, pICMS=p_icms, vICMS=v_icms, vFCP=v_fcp)

    if grp["st"]:
        st_pairs, v_bcst, v_st = _st_fields(rng, base_st, v_icms, p_dest)
        xml_builder.sub_fields(g, ns, st_pairs)
        out.update(vBCST=v_bcst, vST=v_st)
    return out


def _operation_value(item):
    """Valor da operação do item: produto + frete + seguro + outras − desconto."""
    return _r2(
        item["_v_prod"]
        + item["_vFrete"]
        + item["_vSeg"]
        + item["_vOutro"]
        - item["_vDesc"]
    )


def _build_ipi(imposto, ns, ipi, base, v_ipi):
    """Grupo <IPI> a partir de `fiscal_rules.ipi_for` (None = sem grupo)."""
    if ipi is None:
        return {"vIPI": 0.0, "pIPI": 0.0}
    cst, p = ipi
    el = xml_builder.sub(imposto, "IPI", ns)
    xml_builder.sub(el, "cEnq", ns, "999")  # enquadramento: tributação normal
    if cst == "50":
        g = xml_builder.sub(el, "IPITrib", ns)
        xml_builder.sub_fields(
            g,
            ns,
            [
                ("CST", cst),
                ("vBC", _money(base)),
                ("pIPI", f"{p:.4f}"),
                ("vIPI", _money(v_ipi)),
            ],
        )
        return {"vIPI": v_ipi, "pIPI": p}
    g = xml_builder.sub(el, "IPINT", ns)
    xml_builder.sub(g, "CST", ns, cst)
    return {"vIPI": 0.0, "pIPI": 0.0}


def _build_icms_uf_dest(imposto, ns, profile, item, ctx, taxes):
    """Grupo <ICMSUFDest> (EC 87/2015): venda interestadual a não contribuinte.

    Só no regime normal: o Simples Nacional está dispensado do DIFAL nessas
    vendas (ADI 5464, que suspendeu a cláusula nona do Convênio ICMS
    93/2015). Desde 2019 a partilha é 100% para a UF de destino, então o
    emitente recolhe o diferencial entre a alíquota interna do destino e a
    interestadual, mais o FCP do destino. Sem base de ICMS (isento, imune,
    serviço), não há grupo.
    """
    zero = {"vICMSUFDest": 0.0, "vFCPUFDest": 0.0}
    v_bc = taxes.get("vBC", 0.0)
    applies = ctx["difal"] and profile.regime == "normal"
    if not applies or item["kind"] == "service" or not v_bc:
        return zero
    day = ctx["emissao"].date()
    p_dest, p_fcp_dest = fiscal_rules.internal_rate(ctx["dest_uf"], day)
    p_inter = taxes["pICMS"]
    v_dest = max(0.0, _r2(v_bc * (p_dest - p_inter) / 100))
    v_fcp = _r2(v_bc * p_fcp_dest / 100)
    g = xml_builder.sub(imposto, "ICMSUFDest", ns)
    xml_builder.sub_fields(
        g,
        ns,
        [
            ("vBCUFDest", _money(v_bc)),
            ("vBCFCPUFDest", _money(v_bc if p_fcp_dest else 0.0)),
            ("pFCPUFDest", f"{p_fcp_dest:.4f}"),
            ("pICMSUFDest", f"{p_dest:.4f}"),
            ("pICMSInter", f"{p_inter:.2f}"),
            ("pICMSInterPart", "100.0000"),
            ("vFCPUFDest", _money(v_fcp)),
            ("vICMSUFDest", _money(v_dest)),
            ("vICMSUFRemet", "0.00"),
        ],
    )
    item["_difal"] = True
    return {"vICMSUFDest": v_dest, "vFCPUFDest": v_fcp}


def _approx_taxes(profile, item, taxes, ctx):
    """Valor aproximado dos tributos do item (Lei 12.741/2012, `vTotTrib`).

    Regime normal: soma dos tributos efetivos do item (ICMS próprio, FCP, ST,
    ST/monofásico retidos antes, IPI, PIS, COFINS, ISSQN). Simples/MEI, que
    não destacam os tributos: alíquota efetiva do DAS do documento sobre o
    valor do item. Não substitui a tabela IBPT, que estima também os
    tributos embutidos na cadeia; fica abaixo dela, mas coerente com a nota.
    """
    if profile.regime != "normal":
        return _r2(_operation_value(item) * ctx["simples_rate"] / 100)
    keys = (
        "vICMS", "vFCP", "vST", "vICMSSTRet", "vICMSMonoRet",
        "vICMSUFDest", "vFCPUFDest", "vIPI", "vPIS", "vCOFINS", "vISSQN",
    )
    return _r2(sum(taxes.get(k, 0.0) for k in keys))


def _build_pis_cofins(imposto, ns, profile, item, ctx, base):
    """Grupos <PIS> e <COFINS> a partir de `fiscal_rules.pis_cofins_for`."""
    cst, p_pis, p_cofins = fiscal_rules.pis_cofins_for(
        profile.regime, ctx["operation"], item["kind"], item["NCM"], ctx["cumulativo"]
    )
    group = fiscal_rules.pis_cofins_group(cst)
    out = {"cst_pis_cofins": cst}
    for tax, p in (("PIS", p_pis), ("COFINS", p_cofins)):
        el = xml_builder.sub(imposto, tax, ns)
        g = xml_builder.sub(el, f"{tax}{group}", ns)
        v = _r2(base * p / 100) if group == "Aliq" else 0.0
        if group == "NT":
            xml_builder.sub(g, "CST", ns, cst)
        else:
            xml_builder.sub_fields(
                g,
                ns,
                [
                    ("CST", cst),
                    ("vBC", _money(base if group == "Aliq" else 0.0)),
                    (f"p{tax}", f"{p:.4f}"),
                    (f"v{tax}", _money(v)),
                ],
            )
        out[f"v{tax}"] = v
    return out


def _build_issqn(imposto, ns, rng, item, c_mun_fg):
    aliq = rng.choice([2.0, 3.0, 5.0])
    v_iss = _r2(item["_v_prod"] * aliq / 100)
    g = xml_builder.sub(imposto, "ISSQN", ns)
    xml_builder.sub_fields(
        g,
        ns,
        [
            ("vBC", item["vProd"]),
            ("vAliq", f"{aliq:.4f}"),
            ("vISSQN", _money(v_iss)),
            ("cMunFG", c_mun_fg),
            ("cListServ", item["cListServ"]),
            ("indISS", "1"),
            ("indIncentivo", "2"),
        ],
    )
    return {"vISSQN": v_iss, "aliqISS": aliq}


# Alíquotas-teste de 2026 (LC 214/2025): CBS 0,9%, IBS UF 0,1%, IBS Mun 0%.
_P_IBS_UF, _P_IBS_MUN, _P_CBS = 0.10, 0.0, 0.90


def _build_ibscbs(imposto, ns, item):
    v_bc = item["_v_prod"]
    v_uf = _r2(v_bc * _P_IBS_UF / 100)
    v_mun = _r2(v_bc * _P_IBS_MUN / 100)
    v_cbs = _r2(v_bc * _P_CBS / 100)
    g = xml_builder.sub(imposto, "IBSCBS", ns)
    xml_builder.sub_fields(g, ns, [("CST", "000"), ("cClassTrib", "000001")])
    gg = xml_builder.sub(g, "gIBSCBS", ns)
    xml_builder.sub(gg, "vBC", ns, _money(v_bc))
    uf = xml_builder.sub(gg, "gIBSUF", ns)
    xml_builder.sub_fields(
        uf, ns, [("pIBSUF", f"{_P_IBS_UF:.4f}"), ("vIBSUF", _money(v_uf))]
    )
    mun = xml_builder.sub(gg, "gIBSMun", ns)
    xml_builder.sub_fields(
        mun, ns, [("pIBSMun", f"{_P_IBS_MUN:.4f}"), ("vIBSMun", _money(v_mun))]
    )
    xml_builder.sub(gg, "vIBS", ns, _money(_r2(v_uf + v_mun)))
    cbs = xml_builder.sub(gg, "gCBS", ns)
    xml_builder.sub_fields(
        cbs, ns, [("pCBS", f"{_P_CBS:.4f}"), ("vCBS", _money(v_cbs))]
    )
    return {"vBCIBSCBS": v_bc, "vIBSUF": v_uf, "vIBSMun": v_mun, "vCBS": v_cbs}


def _fill_prod_extras(prod, ns, rng, item, emissao, uf):
    """<rastro> (ANVISA, às vezes outros) e <comb>/<med>, nessa ordem, no fim de <prod>."""
    rastros = []
    if item["kind"] == "anvisa" or (item["kind"] == "goods" and rng.random() < 0.05):
        for _ in range(rng.randint(1, 2)):
            d_fab = emissao.date() - datetime.timedelta(days=rng.randint(30, 400))
            d_val = d_fab + datetime.timedelta(days=rng.choice([365, 540, 730, 1095]))
            r = {
                "nLote": f"{rng.randint(10000, 99999999)}",
                "qLote": f"{max(1.0, item['_qtd'] * rng.uniform(0.3, 1.0)):.3f}",
                "dFab": d_fab.isoformat(),
                "dVal": d_val.isoformat(),
            }
            el = xml_builder.sub(prod, "rastro", ns)
            xml_builder.sub_fields(
                el, ns, [(k, r[k]) for k in ("nLote", "qLote", "dFab", "dVal")]
            )
            rastros.append(r)
    item["rastro"] = rastros
    if item["kind"] == "anvisa":
        med = {
            "cProdANVISA": f"1{rng.randint(0, 999999999999):012d}",
            "vPMC": _money(_r2(item["_preco_unit"] * rng.uniform(1.1, 1.6))),
        }
        el = xml_builder.sub(prod, "med", ns)
        xml_builder.sub_fields(
            el, ns, [("cProdANVISA", med["cProdANVISA"]), ("vPMC", med["vPMC"])]
        )
        item["med"] = med
    if item["kind"] == "anp":
        c_anp, desc_anp = item["anp"]
        el = xml_builder.sub(prod, "comb", ns)
        xml_builder.sub_fields(
            el, ns, [("cProdANP", c_anp), ("descANP", desc_anp), ("UFCons", uf)]
        )
        item["comb"] = {"cProdANP": c_anp, "descANP": desc_anp, "UFCons": uf}


_INF_AD_PROD = [
    "Garantia de {g} meses contra defeitos de fabricação.",
    "Pedido {n} item {k}.",
    "Produto conforme especificação técnica {n}.",
    "Lote de produção {n}.",
    "Item sujeito a substituição tributária.",
    "Cor: {cor}. Embalagem com {k} unidades.",
]


def _fill_det(det_el, ns, rng, profile, item, idx, extras):
    det_el.set("nItem", str(idx))
    prod = xml_builder.find_one(det_el, "prod", ns)
    for tag in ("cProd", "xProd", "NCM", "CFOP", "uCom", "qCom", "vUnCom", "vProd"):
        xml_builder.set_text(prod, tag, ns, item[tag])
    xml_builder.set_text(prod, "uTrib", ns, item["uCom"])
    xml_builder.set_text(prod, "qTrib", ns, item["qCom"])
    xml_builder.set_text(prod, "vUnTrib", ns, item["vUnCom"])
    xml_builder.set_text(prod, "cEAN", ns, item["cEAN"])
    xml_builder.set_text(prod, "cEANTrib", ns, item["cEAN"])
    if item.get("CEST"):
        # CEST vem logo depois do NCM (e do NVE, que não é gerado)
        ncm_el = prod.find(f"{{{ns}}}NCM")
        cest_el = ET.Element(f"{{{ns}}}CEST")
        cest_el.text = item["CEST"]
        cest_el.tail = ncm_el.tail
        prod.insert(list(prod).index(ncm_el) + 1, cest_el)
    for tag in ("vFrete", "vSeg", "vDesc", "vOutro"):
        val = item[f"_{tag}"]
        if val > 0:
            xml_builder.set_text(prod, tag, ns, _money(val))
        else:
            xml_builder.remove(prod, tag, ns)
    _fill_prod_extras(prod, ns, rng, item, extras["emissao"], extras["dest_uf"])

    imposto = xml_builder.find_one(det_el, "imposto", ns)
    taxes = {}
    v_oper = _operation_value(item)
    if item["kind"] == "service":
        taxes.update(_build_issqn(imposto, ns, rng, item, extras["c_mun_fg"]))
        taxes.update(
            {
                "vBC": 0.0,
                "vICMS": 0.0,
                "vBCST": 0.0,
                "vST": 0.0,
                "pICMS": 0.0,
                "vIPI": 0.0,
                "pIPI": 0.0,
                "cst": "",
                "orig": "",
            }
        )
    else:
        # IPI antes do ICMS: entra na base do ICMS (consumidor final) e do ST
        ipi = fiscal_rules.ipi_for(
            profile.regime, extras["operation"], item["kind"], item["NCM"]
        )
        v_ipi = _r2(v_oper * ipi[1] / 100) if ipi else 0.0
        taxes.update(
            _build_icms(imposto, ns, rng, profile, item, extras, v_oper, v_ipi)
        )
        taxes.update(_build_ipi(imposto, ns, ipi, v_oper, v_ipi))
        item["_cst_ipi"] = ipi[0] if ipi else ""
    # base de PIS/COFINS sem o ICMS destacado (STF Tema 69; Lei 14.592/2023)
    base_pis = _r2(v_oper - taxes.get("vICMS", 0.0))
    taxes.update(_build_pis_cofins(imposto, ns, profile, item, extras, base_pis))
    item["_cst_pis_cofins"] = taxes["cst_pis_cofins"]
    # partilha do ICMS (DIFAL): depois de COFINS e antes de IBSCBS no leiaute
    taxes.update(_build_icms_uf_dest(imposto, ns, profile, item, extras, taxes))
    if profile.ibs_cbs:
        taxes.update(_build_ibscbs(imposto, ns, item))
    v_tot_trib = _approx_taxes(profile, item, taxes, extras)
    xml_builder.set_text(imposto, "vTotTrib", ns, _money(v_tot_trib))
    taxes["vTotTrib"] = v_tot_trib
    item.update({f"_{k}": v for k, v in taxes.items() if isinstance(v, float)})
    item["CST"] = taxes.get("cst", "")
    item["orig"] = taxes.get("orig", "")
    item["vICMS"] = _money(taxes["vICMS"])
    item["vBC"] = _money(taxes["vBC"])
    item["vIPI"] = _money(taxes["vIPI"])

    if rng.random() < profile.inf_ad_prod_rate:
        options = [
            s
            for s in _INF_AD_PROD
            if "substituição tributária" not in s
            or item.get("_st_mode") in ("substituto", "substituido")
        ]
        txt = rng.choice(options).format(
            g=rng.choice([3, 6, 12, 24]),
            n=rng.randint(1000, 999999),
            k=rng.randint(1, 24),
            cor=rng.choice(["Preto", "Branco", "Azul", "Cinza"]),
        )
        xml_builder.set_text(det_el, "infAdProd", ns, txt)
        item["infAdProd"] = txt
    else:
        xml_builder.remove(det_el, "infAdProd", ns)
        item["infAdProd"] = ""


# --------------------------------------------------------------------------
# Totais, cobrança, pagamento, infAdic, protocolo
# --------------------------------------------------------------------------


def _sum(items, key, kinds=None):
    return _r2(
        sum(i.get(key, 0.0) for i in items if kinds is None or i["kind"] in kinds)
    )


def _fill_totals(root, ns, profile, items, emissao):
    goods = ("goods", "anp", "anvisa")
    t = {
        "vBC": _sum(items, "_vBC"),
        "vICMS": _sum(items, "_vICMS"),
        "vFCP": _sum(items, "_vFCP"),
        "vBCST": _sum(items, "_vBCST"),
        "vST": _sum(items, "_vST"),
        "vProd": _sum(items, "_v_prod", goods),
        "vFrete": _sum(items, "_vFrete"),
        "vSeg": _sum(items, "_vSeg"),
        "vDesc": _sum(items, "_vDesc"),
        "vIPI": _sum(items, "_vIPI"),
        "vPIS": _sum(items, "_vPIS"),
        "vCOFINS": _sum(items, "_vCOFINS"),
        "vOutro": _sum(items, "_vOutro"),
        "vTotTrib": _sum(items, "_vTotTrib"),
    }
    services = [i for i in items if i["kind"] == "service"]
    t["vServ"] = _sum(services, "_v_prod")
    t["vISS"] = _sum(services, "_vISSQN")
    # Fórmula oficial (MOC NF-e, regra W16-xx), sem os termos sempre zero aqui
    t["vNF"] = _r2(
        t["vProd"]
        - t["vDesc"]
        + t["vST"]
        + t["vFrete"]
        + t["vSeg"]
        + t["vOutro"]
        + t["vIPI"]
        + t["vServ"]
    )

    base = "infNFe/total/ICMSTot"
    # Totais do ICMS monofásico retido (NT 2023.001): opcionais, só quando há
    # combustível com CST 61; ficam entre vFCPSTRet e vProd.
    q_mono = round(sum(i.get("_qBCMonoRet", 0.0) for i in items), 4)
    v_mono = _sum(items, "_vICMSMonoRet")
    t.update(qBCMonoRet=q_mono, vICMSMonoRet=v_mono)
    if v_mono:
        tot = xml_builder.find_one(root, base, ns)
        v_prod_el = tot.find(f"{{{ns}}}vProd")
        pos = list(tot).index(v_prod_el)
        for offset, (tag, text) in enumerate(
            (("qBCMonoRet", _money(q_mono)), ("vICMSMonoRet", _money(v_mono)))
        ):
            el = ET.Element(f"{{{ns}}}{tag}")
            el.text, el.tail = text, v_prod_el.tail
            tot.insert(pos + offset, el)

    # Totais da partilha do ICMS (DIFAL): opcionais, logo após vICMSDeson.
    v_fcp_dest = _sum(items, "_vFCPUFDest")
    v_icms_dest = _sum(items, "_vICMSUFDest")
    t.update(vFCPUFDest=v_fcp_dest, vICMSUFDest=v_icms_dest, vICMSUFRemet=0.0)
    if any(i.get("_difal") for i in items):
        tot = xml_builder.find_one(root, base, ns)
        deson = tot.find(f"{{{ns}}}vICMSDeson")
        pos = list(tot).index(deson) + 1
        for offset, (tag, value) in enumerate(
            (
                ("vFCPUFDest", v_fcp_dest),
                ("vICMSUFDest", v_icms_dest),
                ("vICMSUFRemet", 0.0),
            )
        ):
            el = ET.Element(f"{{{ns}}}{tag}")
            el.text, el.tail = _money(value), deson.tail
            tot.insert(pos + offset, el)

    for k in (
        "vBC",
        "vICMS",
        "vFCP",
        "vBCST",
        "vST",
        "vProd",
        "vFrete",
        "vSeg",
        "vDesc",
        "vIPI",
        "vPIS",
        "vCOFINS",
        "vOutro",
        "vNF",
        "vTotTrib",
    ):
        xml_builder.set_text(root, f"{base}/{k}", ns, _money(t[k]))

    if services:
        xml_builder.set_text(
            root, "infNFe/total/ISSQNtot/vServ", ns, _money(t["vServ"])
        )
        xml_builder.set_text(root, "infNFe/total/ISSQNtot/vBC", ns, _money(t["vServ"]))
        xml_builder.set_text(root, "infNFe/total/ISSQNtot/vISS", ns, _money(t["vISS"]))
        xml_builder.set_text(
            root, "infNFe/total/ISSQNtot/dCompet", ns, emissao.date().isoformat()
        )
    else:
        xml_builder.remove(root, "infNFe/total/ISSQNtot", ns)

    if profile.ibs_cbs:
        b = "infNFe/total/IBSCBSTot"
        uf, mun, cbs = (
            _sum(items, "_vIBSUF"),
            _sum(items, "_vIBSMun"),
            _sum(items, "_vCBS"),
        )
        xml_builder.set_text(
            root, f"{b}/vBCIBSCBS", ns, _money(_sum(items, "_vBCIBSCBS"))
        )
        xml_builder.set_text(root, f"{b}/gIBS/gIBSUF/vIBSUF", ns, _money(uf))
        xml_builder.set_text(root, f"{b}/gIBS/gIBSMun/vIBSMun", ns, _money(mun))
        xml_builder.set_text(root, f"{b}/gIBS/vIBS", ns, _money(_r2(uf + mun)))
        xml_builder.set_text(root, f"{b}/gCBS/vCBS", ns, _money(cbs))
        t.update(vIBS=_r2(uf + mun), vCBS=cbs)
    else:
        xml_builder.remove(root, "infNFe/total/IBSCBSTot", ns)
    return t


def _fill_cobr_pag(root, ns, rng, profile, n_nf, v_nf, emissao, is_sale=True):
    """Cobrança (fatura e duplicatas) e pagamento.

    Só venda tem cobrança e pagamento. Devolução, transferência, bonificação
    e remessa saem sem duplicatas e com tPag=90 ("Sem pagamento"), que exige
    vPag zero.
    """
    cobr = xml_builder.find_one(root, "infNFe/cobr", ns)
    dups = []
    if not is_sale:
        xml_builder.remove(root, "infNFe/cobr", ns)
        xml_builder.remove(root, "infNFe/pag/detPag/indPag", ns)
        xml_builder.set_text(root, "infNFe/pag/detPag/tPag", ns, "90")
        xml_builder.set_text(root, "infNFe/pag/detPag/vPag", ns, "0.00")
        return {"nFat": "", "dups": [], "tPag": "90"}
    if profile.cobr:
        n_dup = rng.choices([1, 2, 3, 4, 6], weights=[0.3, 0.25, 0.25, 0.1, 0.1], k=1)[
            0
        ]
        n_fat = n_nf if rng.random() < 0.6 else f"{n_nf}/{rng.randint(1, 9)}"
        xml_builder.set_text(cobr, "fat/nFat", ns, n_fat)
        xml_builder.set_text(cobr, "fat/vOrig", ns, _money(v_nf))
        xml_builder.set_text(cobr, "fat/vLiq", ns, _money(v_nf))
        values = _apportion(v_nf, [1.0] * n_dup)
        step = rng.choice([7, 14, 15, 28, 30])
        first = rng.choice([0, 7, 14, 28, 30])
        clones = xml_builder.clone_repeatable(root, "infNFe/cobr", "dup", ns, n_dup)
        for k, (el, v) in enumerate(zip(clones, values), start=1):
            d = {
                "nDup": f"{k:03d}",
                "dVenc": (
                    emissao.date() + datetime.timedelta(days=first + step * (k - 1))
                ).isoformat(),
                "vDup": _money(v),
            }
            for tag, val in d.items():
                xml_builder.set_text(el, tag, ns, val)
            dups.append(d)
        t_pag, ind_pag = "15", "1"
    else:
        xml_builder.remove(root, "infNFe/cobr", ns)
        n_fat = ""
        t_pag, ind_pag = rng.choice(code_tables.TP_PAG), "0"
    xml_builder.set_text(root, "infNFe/pag/detPag/indPag", ns, ind_pag)
    xml_builder.set_text(root, "infNFe/pag/detPag/tPag", ns, t_pag)
    xml_builder.set_text(root, "infNFe/pag/detPag/vPag", ns, _money(v_nf))
    return {"nFat": n_fat, "dups": dups, "tPag": t_pag}


# Frases do infCpl que só valem em certos documentos
_SIMPLES_ONLY = ("Simples Nacional", "crédito fiscal de IPI")
_ENTREGA_ONLY = ("Local de entrega",)


def _fill_inf_adic(root, ns, rng, faker, profile, nfref=None, operation=""):
    inf_cpl = ""
    if profile.inf_cpl:
        options = [
            s
            for s in code_tables.INF_CPL_SENTENCES
            if (profile.regime != "normal" or not any(k in s for k in _SIMPLES_ONLY))
            and (profile.entrega or not any(k in s for k in _ENTREGA_ONLY))
        ]
        n = rng.choices([1, 3, 6, 14], weights=[0.35, 0.35, 0.2, 0.1], k=1)[0]
        sentences = [
            rng.choice(options).format(
                n=rng.randint(1000, 999999), nome=fake_data.person_name(rng, faker)
            )
            for _ in range(n)
        ]
        inf_cpl = " ".join(sentences)
    if nfref:
        origem = "venda" if operation == "devolucao_venda" else "compra"
        devol = f"Devolução referente à NF-e de {origem}, chave {nfref['refNFe']}."
        inf_cpl = f"{devol} {inf_cpl}".strip()
    inf_fisco = ""
    if rng.random() < 0.2:
        inf_fisco = f"Documento emitido por: {fake_data.person_name(rng, faker)}"

    if inf_cpl:
        xml_builder.set_text(root, "infNFe/infAdic/infCpl", ns, inf_cpl)
    else:
        xml_builder.remove(root, "infNFe/infAdic/infCpl", ns)
    if inf_fisco:
        xml_builder.set_text(root, "infNFe/infAdic/infAdFisco", ns, inf_fisco)
    else:
        xml_builder.remove(root, "infNFe/infAdic/infAdFisco", ns)
    if not inf_cpl and not inf_fisco:
        xml_builder.remove(root, "infNFe/infAdic", ns)
    return {"infCpl": inf_cpl, "infAdFisco": inf_fisco}


def _add_nfref(root, ns, rng, supplier_doc, emissao):
    """<NFref> da devolução: chave da NF-e de compra, emitida pelo fornecedor
    (o destinatário desta nota) de 5 a 120 dias antes. Mesmas regras
    anti-validade da chave principal (cUF 00, DV corrompido)."""
    compra = emissao - datetime.timedelta(days=rng.randint(5, 120))
    chave = fake_data.access_key(
        rng,
        cnpj_digits=supplier_doc,
        serie=str(rng.choice([1, 1, 2, 3])),
        numero=str(rng.randint(1, 999999)),
        emissao_aamm=compra.strftime("%y%m"),
    )
    ide = xml_builder.find_one(root, "infNFe/ide", ns)
    c_mun = ide.find(f"{{{ns}}}cMunFG")
    nfref = ET.Element(f"{{{ns}}}NFref")
    ref = xml_builder.sub(nfref, "refNFe", ns, chave)
    ref.tail = c_mun.tail
    nfref.text, nfref.tail = c_mun.tail, c_mun.tail
    ide.insert(list(ide).index(c_mun) + 1, nfref)
    return {"refNFe": chave, "dhEmi_compra": compra.date().isoformat()}


def _wrap_nfeproc(root, ns, rng, chave, emissao):
    proc = ET.Element(f"{{{ns}}}nfeProc", {"versao": "4.00"})
    proc.append(root)
    prot = xml_builder.sub(proc, "protNFe", ns)
    prot.set("versao", "4.00")
    inf = xml_builder.sub(prot, "infProt", ns)
    dh_rec = emissao + datetime.timedelta(seconds=rng.randint(2, 600))
    n_prot = "1" + "00" + emissao.strftime("%y") + f"{rng.randint(0, 9999999999):010d}"
    xml_builder.sub_fields(
        inf,
        ns,
        [
            ("tpAmb", "2"),  # regra anti-validade: protocolo também de homologação
            ("verAplic", "SYNTH-HOM"),
            ("chNFe", chave),
            ("dhRecbto", dh_rec.strftime("%Y-%m-%dT%H:%M:%S-03:00")),
            ("nProt", n_prot),
            (
                "digVal",
                "".join(
                    rng.choice(
                        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
                    )
                    for _ in range(27)
                )
                + "=",
            ),
            ("cStat", "100"),
            ("xMotivo", "Autorizado o uso da NF-e"),
        ],
    )
    return proc, {
        "nProt": n_prot,
        "dhRecbto": dh_rec.strftime("%Y-%m-%dT%H:%M:%S-03:00"),
    }


def _render_spec(profile, emissao=None, seed=None) -> dict:
    """Config do renderer (serializável; convertida em DanfeConfig por `render_kwargs`)."""
    erp = getattr(profile, "erp_style", "standard")
    if profile.font_courier:
        font_type = "Courier"
    elif getattr(profile, "font_helvetica", False):
        font_type = "Helvetica"
    else:
        font_type = "Times"

    if erp == "minimal_open":
        table_style = "open_bottom"
    elif erp in ("linx_autosystem", "xpert", "galago", "classic_landscape"):
        table_style = "full_vertical_grid"
    else:
        table_style = "full_frame"

    if erp == "linx_autosystem":
        cols_preset = "fuel_anp"
    elif erp == "xpert":
        cols_preset = "discount_liquid"
    else:
        cols_preset = "standard"

    dt_str = emissao.strftime("%d/%m/%Y %H:%M:%S") if emissao else "01/01/2025 12:00:00"
    sub_emit_credit = ""
    mid_page_credit = ""
    footer_left_text = ""
    footer_right_text = ""
    if erp == "linx_autosystem":
        footer_left_text = "LINX SISTEMAS E CONSULTORIA LTDA - AutoSystem 3.2.5.12 - www.linx.invalid"
    elif erp == "xpert":
        sub_emit_credit = "xpert v3.5 - xpert.invalid"
        footer_left_text = "(c)1993-2025 xpert v3.5 - xpert.invalid"
        footer_right_text = f"DATA E HORA DA IMPRESSÃO: {dt_str}"
    elif erp == "galago":
        mid_page_credit = "Implante esta NF-e na sua empresa: www.galago.invalid"
    elif erp == "minimal_open":
        footer_left_text = f"DATA E HORA DA IMPRESSÃO  {dt_str}"

    return {
        "receipt_pos": "bottom" if profile.receipt_bottom else "top",
        "font_type": font_type,
        # fonte grande só com Times: em Helvetica/Courier os números da tabela de
        # itens quebram no meio ("610 / 2"), o que não ocorre em DANFE real
        "font_size": "BIG" if (profile.font_big and font_type == "Times") else "SMALL",
        "display_pis_cofins": profile.display_pis_cofins,
        "invoice_display": "duplicates_only" if profile.duplicates_only else "full",
        "decimals": profile.decimals,
        "landscape": profile.landscape,
        "erp_style": erp,
        "has_logo": getattr(profile, "has_logo", False),
        "logo_seed": seed,
        "product_table_style": table_style,
        "product_columns_preset": cols_preset,
        "vertical_block_labels": getattr(profile, "vertical_block_labels", False),
        "sub_emit_credit": sub_emit_credit,
        "mid_page_credit": mid_page_credit,
        "footer_left_text": footer_left_text,
        "footer_right_text": footer_right_text,
    }


def render_kwargs(field_values: dict) -> dict:
    """field_values["_render"] -> kwargs de `Danfe(xml, **kwargs)`."""
    from renderers.danfe.config import (
        DanfeConfig,
        DecimalConfig,
        FontSize,
        FontType,
        FooterStamp,
        InvoiceDisplay,
        ProductColumnsPreset,
        ProductDescriptionConfig,
        ProductTableStyle,
        ReceiptPosition,
    )
    from generator.branding.logo_factory import generate_company_logo

    spec = field_values.get("_render")
    if not spec:
        return {}
    items = field_values.get("items", [])
    logo_buf = None
    if spec.get("has_logo"):
        logo_rng = random.Random(spec.get("logo_seed") or 0)
        erp = spec.get("erp_style", "standard")
        preferred_style = (
            "badge_seal" if erp == "galago" else ("fuel_shield" if erp in ("linx_autosystem", "xpert") else None)
        )
        logo_buf = generate_company_logo(
            logo_rng, field_values.get("emit_xNome", "EMPRESA"), style=preferred_style
        )
    return {
        "config": DanfeConfig(
            logo=logo_buf,
            receipt_pos=ReceiptPosition(spec["receipt_pos"]),
            font_type=FontType(spec["font_type"]),
            font_size=FontSize[spec["font_size"]],
            display_pis_cofins=spec["display_pis_cofins"],
            invoice_display=(
                InvoiceDisplay.DUPLICATES_ONLY
                if spec["invoice_display"] == "duplicates_only"
                else InvoiceDisplay.FULL_DETAILS
            ),
            decimal_config=DecimalConfig(
                price_precision=spec["decimals"], quantity_precision=spec["decimals"]
            ),
            product_description_config=ProductDescriptionConfig(
                display_branch=any(i.get("rastro") for i in items),
                display_anp=any(i.get("comb") for i in items),
                display_anvisa=any(i.get("med") for i in items),
            ),
            display_homologation_dest_warning=False,
            product_table_style=ProductTableStyle(spec.get("product_table_style", "full_frame")),
            product_columns_preset=ProductColumnsPreset(spec.get("product_columns_preset", "standard")),
            vertical_block_labels=bool(spec.get("vertical_block_labels", False)),
            sub_emit_credit=spec.get("sub_emit_credit", ""),
            mid_page_credit=spec.get("mid_page_credit", ""),
            footer_left_text=spec.get("footer_left_text", ""),
            footer_stamp=FooterStamp(text=spec.get("footer_right_text", "")),
        )
    }


# --------------------------------------------------------------------------
# Entrada pública
# --------------------------------------------------------------------------


def generate_danfe(
    seed=None,
    num_items=None,
    profile_overrides=None,
    cnpj_alnum_ratio=fake_data.DEFAULT_CNPJ_ALNUM_RATIO,
    erp_preset=None,
):
    rng = random.Random(seed)
    faker = Faker("pt_BR")
    faker.seed_instance(seed)
    ns = _NS

    overrides = dict(profile_overrides or {})
    if num_items is not None:
        overrides["n_items"] = num_items
    if erp_preset is not None:
        overrides.setdefault("erp_style", erp_preset)
        overrides.setdefault("has_logo", True)
        if erp_preset == "classic_landscape":
            overrides.setdefault("landscape", True)
            overrides.setdefault("vertical_block_labels", True)
        else:
            overrides.setdefault("landscape", False)
    profile = sample_profile(rng, overrides)

    root = xml_builder.load_template(_TEMPLATE_PATH).getroot()
    fv = {}

    fv.update(_fill_emit(root, ns, rng, faker, profile, cnpj_alnum_ratio))
    emit_end = fv["emit_endereco"]
    # Operação do documento: define natOp, finNFe, destinatário e CFOPs.
    # Perfil com ISSQN (ex.: leiaute Galago) só existe em venda.
    operation = fiscal_rules.sample_operation(rng, force_sale=profile.issqn)
    is_sale = operation in fiscal_rules.SALE_OPERATIONS
    # cliente (PF ou PJ) só em venda e devolução de venda; demais operações
    # são entre empresas
    dest_pj = profile.dest_pj or not (is_sale or operation == "devolucao_venda")
    fv.update(
        _fill_dest(
            root, ns, rng, faker, cnpj_alnum_ratio, fv, operation, dest_pj
        )
    )
    interstate = fv["dest_endereco"]["uf"] != emit_end["uf"]
    fv["operacao"] = operation

    for tag in ("retirada", "entrega"):
        if getattr(profile, tag):
            fv[tag] = _fill_location(root, ns, rng, faker, tag, cnpj_alnum_ratio)
        else:
            xml_builder.remove(root, f"infNFe/{tag}", ns)
            fv[tag] = None

    # --- ide ---
    emissao = fake_data.recent_datetime(rng)
    dh_emi = emissao.strftime("%Y-%m-%dT%H:%M:%S-03:00")
    serie = str(rng.choice([1, 1, 1, 2, 3, 10, 101]))
    n_nf = str(rng.randint(1, 999999))
    c_nf = f"{rng.randint(0, 99999999):08d}"
    nat_op = fiscal_rules.nat_op(operation, rng)
    if fv["dest_doc_type"] == "cpf":
        ind_final = "1"
    elif is_sale or operation == "bonificacao":
        ind_final = rng.choice(["0", "1"])  # revenda/industrialização ou uso e consumo
    else:
        ind_final = "0"
    ide = {
        "cUF": emit_end["municipality_code"][:2],
        "cNF": c_nf,
        "natOp": nat_op,
        "serie": serie,
        "nNF": n_nf,
        "dhEmi": dh_emi,
        "dhSaiEnt": dh_emi,
        "idDest": "2" if interstate else "1",
        "cMunFG": emit_end["municipality_code"],
        "tpImp": "2" if profile.landscape else "1",
        "tpAmb": "2",  # regra anti-validade não-negociável (PLANO_GERADOR.md 9.5)
        "tpNF": fiscal_rules.tp_nf(operation),
        "finNFe": fiscal_rules.OPERATIONS[operation]["fin_nfe"],
        "indFinal": ind_final,
        "indPres": rng.choice(["0", "1", "2", "9"]) if is_sale else "9",
    }
    for k, v in ide.items():
        xml_builder.set_text(root, f"infNFe/ide/{k}", ns, v)

    fv["nfref"] = None
    if operation == "devolucao_compra":  # NF-e de compra, emitida pelo fornecedor
        fv["nfref"] = _add_nfref(root, ns, rng, fv["dest_doc"], emissao)
    elif operation == "devolucao_venda":  # NF-e de venda, emitida por nós
        fv["nfref"] = _add_nfref(root, ns, rng, fv["emit_cnpj"], emissao)

    chave = fake_data.access_key(
        rng,
        cnpj_digits=fv["emit_cnpj"],
        serie=serie,
        numero=n_nf,
        emissao_aamm=emissao.strftime("%y%m"),
    )
    xml_builder.set_text(root, "infNFe/ide/cDV", ns, chave[-1])
    xml_builder.set_attr(root, "infNFe", ns, "Id", f"NFe{chave}")
    fv.update(
        {
            "dhEmi": dh_emi,
            "serie": serie,
            "nNF": n_nf,
            "cNF": c_nf,
            "natOp": nat_op,
            "tpAmb": "2",
            "chave_acesso": chave,
        }
    )

    # --- itens ---
    ctx = {
        "operation": operation,
        "interstate": interstate,
        "emissao": emissao,
        "emit_uf": emit_end["uf"],
        "dest_uf": fv["dest_endereco"]["uf"],
        "contribuinte": fv["dest_doc_type"] == "cnpj",  # PJ sempre com IE aqui
        # venda interestadual a não contribuinte: partilha do ICMS (EC 87/2015)
        "difal": interstate and is_sale and fv["dest_doc_type"] == "cpf",
        "ind_final": ind_final,
    }
    items = [_make_item(rng, profile, ctx) for _ in range(profile.n_items)]
    if profile.issqn and not any(i["kind"] == "service" for i in items):
        items[-1] = _make_item(rng, profile, ctx, force_service=True)

    weights = [i["_v_prod"] for i in items]
    doc_frete = (
        _r2(sum(weights) * rng.uniform(0.01, 0.08))
        if profile.frete_seguro_outros
        else 0.0
    )
    doc_seg = (
        _r2(sum(weights) * rng.uniform(0.002, 0.01))
        if profile.frete_seguro_outros and rng.random() < 0.5
        else 0.0
    )
    doc_outro = (
        _r2(sum(weights) * rng.uniform(0.002, 0.02))
        if profile.frete_seguro_outros and rng.random() < 0.3
        else 0.0
    )
    doc_desc = _r2(sum(weights) * rng.uniform(0.01, 0.1)) if profile.desconto else 0.0
    for key, total in (
        ("_vFrete", doc_frete),
        ("_vSeg", doc_seg),
        ("_vOutro", doc_outro),
        ("_vDesc", doc_desc),
    ):
        for item, part in zip(items, _apportion(total, weights)):
            item[key] = part

    extras = {
        **ctx,
        "c_mun_fg": emit_end["municipality_code"],
        "cumulativo": rng.random() < 0.5,  # Lucro Presumido vs Lucro Real
        # alíquota efetiva do DAS (Simples/MEI), para o vTotTrib
        "simples_rate": round(rng.uniform(4.0, 14.0), 2),
    }
    clones = xml_builder.clone_repeatable(root, "infNFe", "det", ns, len(items))
    for idx, (det_el, item) in enumerate(zip(clones, items), start=1):
        _fill_det(det_el, ns, rng, profile, item, idx, extras)

    totals = _fill_totals(root, ns, profile, items, emissao)

    peso_base = sum(i["_qtd"] for i in items) * rng.uniform(0.1, 2.0)
    fv["transp"] = _fill_transp(
        root, ns, rng, faker, profile, cnpj_alnum_ratio, peso_base
    )
    fv["cobr"] = _fill_cobr_pag(
        root, ns, rng, profile, n_nf, totals["vNF"], emissao, is_sale=is_sale
    )
    fv.update(
        _fill_inf_adic(root, ns, rng, faker, profile, fv.get("nfref"), operation)
    )

    out_root = root
    fv["protocolo"] = None
    if profile.nfe_proc:
        out_root, fv["protocolo"] = _wrap_nfeproc(root, ns, rng, chave, emissao)

    fv.update(
        {
            "items": items,
            "totals": totals,
            "total_vProd": totals["vProd"],
            "total_vICMS": totals["vICMS"],
            "total_vPIS": totals["vPIS"],
            "total_vCOFINS": totals["vCOFINS"],
            "total_vNF": totals["vNF"],
            "_profile": profile.to_dict(),
            "_render": _render_spec(profile, emissao=emissao, seed=seed),
            "_template_id": TEMPLATE_ID,
            "_doc_formats": _doc_formats(fv),
        }
    )
    return xml_builder.to_string(out_root), fv


def _doc_formats(fv) -> dict:
    """Formato do identificador de cada parte (numérico/alfanumérico/CPF),
    para estratificar avaliação de OCR/KIE por formato de CNPJ."""
    out = {
        "emit": _doc_format(fv["emit_cnpj"], "cnpj"),
        "dest": _doc_format(fv["dest_doc"], fv["dest_doc_type"]),
    }
    for k in ("retirada", "entrega", "transp"):
        part = fv.get(k)
        if part:
            out[k] = _doc_format(part["doc"], part["doc_type"])
    return out
