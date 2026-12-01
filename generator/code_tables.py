"""Tabelas de códigos fiscais curadas à mão.

As tabelas oficiais completas (NCM, TIPI, CEST) ficam em generator/data/ e
são lidas por `generator.fiscal_catalog`. Aqui ficam só os itens especiais
(que exigem grupos próprios no XML) e os códigos dos grupos de ICMS.
"""

# Itens com grupos específicos no XML: `kind` decide se o item ganha
# <comb> (ANP), <med> (ANVISA) + <rastro>, ou é um serviço (ISSQN).
# Cada variante pareia descrição, código ANP e CEST, para que "S500" nunca
# saia com o código ANP do S10. NCMs e CESTs conferidos na NCM vigente e no
# Convênio ICMS 142/2018 (CEST 06.006.05 = "Óleo diesel B S10 (mistura
# obrigatória)", NCM 2710.19.21). Medicamentos: o CEST depende da lista
# (positiva/negativa/neutra) e é sorteado entre os do NCM.
SPECIAL_PRODUCT_CATEGORIES = {
    "Óleo diesel": {
        "ncm": "27101921", "unit": "L", "kind": "anp",
        "variants": [
            {
                "label": "B S10",
                "anp": ("820101034", "OLEO DIESEL B S10 - COMUM"),
                "cest": "0600605",
            },
            {
                "label": "B S500",
                "anp": ("820101012", "OLEO DIESEL B S500 - COMUM"),
                "cest": "0600601",
            },
        ],
    },
    "Gasolina": {
        "ncm": "27101259", "unit": "L", "kind": "anp",
        "variants": [
            {
                "label": "C comum",
                "anp": ("320102001", "GASOLINA C COMUM"),
                "cest": "0600201",
            },
            {
                "label": "C aditivada",
                "anp": ("320102002", "GASOLINA C ADITIVADA"),
                "cest": "0600201",
            },
        ],
    },
    "Dipirona sódica": {
        # dipirona é da posição 29.33 (NCM 2933.11.11) -> 3004.90.69
        "ncm": "30049069", "unit": "CX", "kind": "anvisa",
        "variants": [
            {"label": v} for v in ("500mg 10 comp", "1g 10 comp", "gotas 20ml")
        ],
    },
    "Amoxicilina": {
        "ncm": "30041012", "unit": "CX", "kind": "anvisa",
        "variants": [{"label": v} for v in ("500mg 21 caps", "875mg 14 comp")],
    },
    "Serviço de instalação": {
        "ncm": "00", "unit": "SV", "kind": "service", "cListServ": "14.06",
        "variants": [
            {"label": v} for v in ("elétrica", "hidráulica", "de equipamento")
        ],
    },
    "Serviço de manutenção": {
        "ncm": "00", "unit": "SV", "kind": "service", "cListServ": "14.01",
        "variants": [{"label": v} for v in ("preventiva", "corretiva")],
    },
}

# Regime normal (CRT 3): CST do ICMS -> grupo XML e campos que ele carrega.
# Quais CSTs cabem em cada CFOP fica em generator/data/cfop_cst.csv.
ICMS_CST_GROUPS = {
    "00": {"tag": "ICMS00", "bc": True, "st": False, "red": False},
    "10": {"tag": "ICMS10", "bc": True, "st": True, "red": False},
    "20": {"tag": "ICMS20", "bc": True, "st": False, "red": True},
    "40": {"tag": "ICMS40", "bc": False, "st": False, "red": False},
    "41": {"tag": "ICMS40", "bc": False, "st": False, "red": False},
    "50": {"tag": "ICMS40", "bc": False, "st": False, "red": False},
    "60": {"tag": "ICMS60", "bc": False, "st": False, "red": False},
    "61": {"tag": "ICMS61", "bc": False, "st": False, "red": False},
    "90": {"tag": "ICMS90", "bc": True, "st": False, "red": False},
}

# Simples Nacional / MEI (CRT 1 ou 4): CSOSN -> grupo XML.
CSOSN_GROUPS = {
    "101": {"tag": "ICMSSN101", "credit": True},
    "102": {"tag": "ICMSSN102", "credit": False},
    "103": {"tag": "ICMSSN102", "credit": False},
    "201": {"tag": "ICMSSN201", "credit": True, "st": True},
    "202": {"tag": "ICMSSN202", "credit": False, "st": True},
    "300": {"tag": "ICMSSN102", "credit": False},
    "400": {"tag": "ICMSSN102", "credit": False},
    "500": {"tag": "ICMSSN500", "credit": False},
    "900": {"tag": "ICMSSN900", "credit": False},
}

TP_PAG = ["01", "03", "04", "15", "17", "99"]  # dinheiro, crédito, débito, boleto, PIX, outros

ESPECIES_VOLUME = ["CAIXA", "VOLUME", "PALLET", "FARDO", "SACO", "PACOTE"]

INF_CPL_SENTENCES = [
    "Documento emitido por ME ou EPP optante pelo Simples Nacional.",
    "Não gera direito a crédito fiscal de IPI.",
    "Pedido de compra nº {n}.",
    "Mercadoria entregue conforme pedido {n}.",
    "Vendedor: {nome}.",
    "Valor aproximado dos tributos conforme Lei 12.741/2012.",
    "Retenção de PIS/COFINS/CSLL conforme legislação vigente.",
    "Prazo para reclamação de avarias: 7 dias após o recebimento.",
    "Referente ao contrato {n}.",
    "Local de entrega diferente do endereço do destinatário.",
]
