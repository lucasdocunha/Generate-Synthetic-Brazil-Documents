# Generate Synthetic Brazil Documents

Gerador de **documentos fiscais brasileiros sintéticos** para pesquisa em OCR, Document AI e modelos de visão-linguagem. Cada amostra traz o XML fiscal, o PDF, imagens limpas e degradadas, anotações (texto com bounding box, campos e objetos) e, para os tipos suportados, o HTML e o Markdown da página.

> **Uso para pesquisa.** Os dados são sintéticos: empresas, CNPJs, CPFs, chaves de acesso e QR Codes não são reais, e os documentos não têm validade fiscal. O código é livre para pesquisa, ensino e uso não comercial. Termos em [`LICENSE-PESQUISA.md`](LICENSE-PESQUISA.md).

Os renderizadores de `renderers/` são derivados do [BrazilFiscalReport](https://github.com/Engenere/BrazilFiscalReport) (LGPL-3.0). Detalhes em [`renderers/NOTICE.md`](renderers/NOTICE.md) e [`LICENSE`](LICENSE).

## Instalação

```bash
pip install -e .
python -m playwright install chromium   # só para --image-source html
```

## Uso

```bash
# 100 amostras de um tipo, com HTML e Markdown
python -m pipeline.cli generate --doctype danfe --count 100 --seed 42 --html --out dataset

# todos os tipos
python -m pipeline.cli generate --all --count 100 --out dataset

# conferir e resumir um lote
python -m pipeline.cli validate danfe --out dataset
python -m pipeline.cli stats danfe --out dataset
```

Opções úteis: `--seed` (mesma seed, mesmo lote), `--workers N`, `--cnpj-alnum-ratio 0.3` (fração de CNPJs alfanuméricos), `--image-source html` (imagem renderizada do HTML, em vez do PDF). O lote é retomável: rodar o mesmo comando de novo continua de onde parou.

## Configuração por YAML

Para gerar só o que você precisa, descreva a rodada num YAML (exemplos em [`examples/configs/`](examples/configs/)):

```bash
python -m pipeline.cli generate --config examples/configs/qwen_vl_50k.yaml
python -m pipeline.cli generate -c examples/configs/so_pdfs.yaml --count 200 --out /tmp/pdfs
```

| Bloco | O que controla |
|---|---|
| `run` | `count` (**total** de amostras), `seed`, `workers`, `out_dir`, `splits` |
| `documents` | mix de tipos em % (`weight`) e variantes por tipo: `cnpj_alnum_ratio`, `erp_style` e `profile` (DANFE), `portal_variant` (Portal NF-e), `city_layout` (NFS-e legada) |
| `render` | `dpi` (lista = uniforme, mapa = pesos) e `image_source` |
| `augmentation` | pesos de `artifact_preset` (carimbo, POS, assinatura, riscos), `scan_mode` e `tilt`; `enabled: false` desliga a degradação |
| `outputs` | quais artefatos gravar: `xml`, `pdf`, `images`, `images_aug`, `images_geo`, `labels`, `html` |
| `exports` | formatos de treino (hoje `qwen_vl`) |

Os pesos são relativos (`55/10/35` ou `0.55/0.10/0.35`). Chave ausente mantém o comportamento de antes, com as mesmas seeds; chave desconhecida ou valor inválido é erro com o caminho do campo. O mix reparte `count` pelo método do maior resto, então a soma é exata. Em `profile`, um número é a probabilidade de ligar um campo booleano do `NfeProfile`, `true`/`false` fixa o campo e um mapa dá pesos para valores categóricos (`regime: {normal: 55, mei: 10}`).

Uma base completa de exemplo (50k NF-e, 95% scan, só `images_aug` + labels) está em [`examples/configs/nfe_realista_50k.yaml`](examples/configs/nfe_realista_50k.yaml) e roda no Slurm com `sbatch slurm/gerar_base_yaml.sh`.

Sem imagens a gravar nem export de treino (`images`, `images_aug` e `exports` desligados), a rasterização e a degradação são puladas: só PDF, XML e labels, bem mais rápido. Nesse caso o label traz as bboxes da página limpa. Para mudar `outputs` numa pasta já gerada use `--force` ou outra `out_dir`; `--count`, `--seed`, `--workers` e `--out` na linha de comando valem mais que o YAML.

## Export para Qwen-VL

Com `exports.qwen_vl.enabled: true`, cada amostra vira uma linha de conversa em `<out>/qwen_vl/{train,val,test}.jsonl`:

```json
{"messages": [
  {"role": "user", "content": "<image>Extract the document fields. Return JSON with label, text and bbox_2d."},
  {"role": "assistant", "content": "[{\"label\": \"emit_cnpj_cpf\", \"text\": \"12.345.678/0001-90\", \"bbox_2d\": [412, 88, 640, 112]}]"}],
 "images": ["images/danfe/0000/danfe_train_00000123.png"]}
```

- Os campos vêm de `labels/` (um item por `field_id` casado com bbox), sobre a imagem **degradada** (`images_aug`, já inclinada e com carimbos). `labels.include`/`exclude` filtram por glob e `labels.rename` troca o nome (`emit_cnpj_cpf: cnpj_emitente`). Campos cobertos por carimbo, POS ou assinatura (`occlusion_threshold`) e caixas menores que `min_box_px` ficam de fora; os itens saem em ordem de leitura.
- A imagem gravada em `qwen_vl/images/` já está redimensionada por `smart_resize` (lados múltiplos de `factor`, área entre `min_pixels` e `max_pixels`) e `bbox_2d` é `[x1, y1, x2, y2]` em pixels **dessa** imagem, nunca da original. Fixe os mesmos `min_pixels`/`max_pixels` no processor do treino.
- `model: qwen2_5_vl` usa fator 28 e pixels absolutos. `model: qwen3_vl` usa fator 32 e coordenadas normalizadas em 0-1000. Os valores usados ficam em `qwen_vl/dataset_info.json`.
- `pages: all` exporta também as páginas 2 em diante (imagem limpa, já que só a página 1 é degradada).
- `text` é o texto do trecho impresso no PDF, o mesmo que a caixa cobre, e não o valor bruto do XML. Um trecho com mais de um campo gera um item por campo, com a mesma caixa.

Para refazer o JSONL com outros `min_pixels`, prompt, labels ou modelo sem regenerar as amostras (precisa de `outputs.labels` e `outputs.images_aug` ligados):

```bash
python -m pipeline.cli export-qwen --config examples/configs/qwen_vl_50k.yaml --out dataset
```

## Tipos de documento

| `--doctype` | Documento | Variações |
|---|---|---|
| `danfe` | DANFE (NF-e) | 6 leiautes de ERP |
| `nfe_portal` | Consulta do Portal da NF-e | clássico (Fazenda) e moderno (SVRS) |
| `dacte` | DACTE (CT-e) | modal dutoviário |
| `damdfe` | DAMDFE (MDF-e) | modal aéreo |
| `danfse` | DANFSe v2.0 (NFS-e nacional) | CNPJ numérico e alfanumérico |
| `dacce` | DACCe (carta de correção) | — |
| `nfse_legado` | NFS-e legada (Ginfes v03) | Ginfes, 5 capitais e 5 genéricos |

Veja todos os leiautes e efeitos visualmente na **[galeria](examples/galeria.md)**.

## NF-e: coerência fiscal

Os itens da NF-e (`danfe` e `nfe_portal`) usam tabelas oficiais e regras fiscais reais, para que NCM, CFOP, CST e alíquotas façam sentido juntos:

- **Mercadoria:** NCM vigente sorteado da tabela completa (~10,5 mil códigos), com descrição derivada do texto oficial, GTIN com DV válido e CEST quando o NCM está no Convênio ICMS 142/2018. Unidade e faixa de preço vêm do tipo de mercadoria (`mercadorias.csv`), e a quantidade é coerente com o preço: máquina pesada sai com 1 unidade, parafuso com centenas.
- **Operação:** cada nota é venda de terceiros, venda de produção, transferência entre filiais, devolução de compra, devolução de venda (nota de **entrada**, `tpNF=0`), bonificação ou remessa para conserto. A operação define `natOp`, `finNFe`, `tpNF`, o destinatário, o CFOP (5/6 saída, 1/2 entrada) e o pagamento (fora de venda, sem duplicatas e `tPag=90`). Devoluções levam `NFref`.
- **ICMS:** CST/CSOSN da matriz CFOP × regime. ST só para NCM com CEST, monofásico (CST 61, também no Simples) para combustível, isento/imune por NCM. Alíquota interna modal da UF **vigente na data de emissão** (histórico desde 2022, com FCP no RJ) ou interestadual de 4/7/12%.
- **DIFAL:** parte das vendas a pessoa física vai para outra UF (CFOP 6107/6108), com o grupo de partilha `ICMSUFDest` no regime normal. O Simples está dispensado (ADI 5464).
- **IPI e PIS/COFINS:** IPI pela TIPI, só na venda de produção do regime normal. PIS/COFINS monofásico, alíquota zero ou regime de apuração, conforme o NCM. Base sem o ICMS. `vTotTrib` é a soma dos tributos da nota.

As tabelas ficam em `generator/data/`. NCM, TIPI e CEST são gerados das fontes oficiais (Siscomex, Receita Federal, Confaz) por `python tools/build_fiscal_tables.py`. CFOP, matriz CFOP × CST, alíquotas por UF e data, PIS/COFINS, *ad rem* de combustíveis e faixas de preço por mercadoria são curados à mão, com a base legal ou a categoria em cada linha, e merecem revisão de quem é da área. Os preços são referência aproximada de mercado, não cotação. O `validate` audita cada XML de NF-e contra essas regras.

Fora do modelo: outras notas de entrada além da devolução de venda (compra de produtor rural, importação), DIFAL em operações com contribuinte, vendas ao exterior e reforma tributária além do IBS/CBS de teste.

## Saída

Cada amostra gera, em `<out>/<doctype>/`:

| Pasta | Conteúdo |
|---|---|
| `xml/` | XML fiscal de origem (verdade de campo) |
| `pdfs/` | PDF vetorial |
| `images/` | página limpa (150, 200 ou 300 dpi) |
| `images_aug/` | página com degradações: carimbo, assinatura, POS, inclinação, scanner |
| `labels/` | anotações em JSON (abaixo) |
| `html_clean/`, `md/` | com `--html`: documento descrito sem CSS, par de `images/` |
| `html_visible/`, `md_visible/` | com `--html`: o que a imagem degradada mostra, par de `images_aug/` |
| `manifest.parquet` | índice do lote |

O `labels/<id>.json` traz `elements` (cada trecho de texto com `bbox` em mm e os 4 vértices exatos), `ocr` (texto completo e por página), `kie` (campos por papel: emitente, destinatário, totais, itens) e `layout.special_objects` (carimbos, QR, código de barras, assinatura, POS, com a transcrição).

Os splits são 80/10/10 (`train/val/test`). A seed de cada amostra deriva de `(seed, tipo, split, índice)`, então o mesmo comando gera o mesmo lote.

## Exemplos

- [`examples/galeria.md`](examples/galeria.md): uma imagem de cada tipo, variação e efeito.
- [`examples/pdfs/`](examples/pdfs/): PDFs de exemplo, incluindo a NFS-e legada por capital.
- [`examples/README.md`](examples/README.md): antes e depois de cada efeito de degradação, com o parâmetro que o liga.
- [`examples/nfse_legado.md`](examples/nfse_legado.md): uma amostra completa da NFS-e legada, do XML ao Markdown.

## Código

| Pasta | Função |
|---|---|
| `generator/` | dados falsos, XML, geradores por tipo e labels; `fiscal_catalog.py` e `fiscal_rules.py` com as regras fiscais da NF-e |
| `generator/data/` | tabelas fiscais (NCM, TIPI, CEST, CFOP, CST, ICMS por UF, PIS/COFINS) |
| `renderers/` | PDFs (fpdf2) de cada tipo |
| `htmlgen/` | HTML e Markdown de cada tipo |
| `augmentation/` | degradações: carimbo, assinatura, POS, inclinação, scanner |
| `pipeline/` | CLI, YAML de execução (`yaml_config.py`), sorteios (`sampling.py`) e fluxo por amostra |
| `export/`, `validation/`, `rasterization/` | escrita do lote, export Qwen-VL (`export/qwen.py`), auditoria (inclusive fiscal da NF-e), PDF para imagem |
| `tools/` | geração de tabelas a partir de fontes oficiais |

Para gerar um PDF ou uma amostra direto em Python, veja `pipeline/single.py` (`generate_one`) e `pipeline/registry.py` (`DOCTYPES`).

Para adicionar um tipo: um gerador em `generator/<tipo>.py`, um renderizador em `renderers/<tipo>.py`, as funções de label em `generator/labels/` e uma entrada em `pipeline/registry.py`. A NFS-e legada é o modelo.

## Testes

```bash
pytest -q
```
