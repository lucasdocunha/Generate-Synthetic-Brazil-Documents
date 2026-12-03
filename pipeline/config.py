"""Configuração de execução (PLANO_GERADOR.md secao 2, `config/` — não
confundir com `generator/schemas/`, que é "o que é um DANFE", não "quanto
gerar nesta rodada").

`RunConfig` é o objeto de execução; pode ser montado à mão (CLI com flags) ou
a partir de um YAML (`pipeline/yaml_config.py::load_config`).
"""

from dataclasses import dataclass, field

from export.qwen import QwenConfig

# artefatos que `outputs` pode ligar/desligar (html e images_geo têm flags próprias)
OUTPUT_KEYS = ("xml", "pdf", "images", "images_aug", "labels")


def default_outputs() -> dict:
    return dict.fromkeys(OUTPUT_KEYS, True)


def _all_doctypes() -> list:
    # registro único de tipos: um tipo novo entra no --all automaticamente
    from pipeline.registry import DOCTYPES

    return list(DOCTYPES)


@dataclass
class SampleOptions:
    """O que muda no fluxo de UMA amostra quando há YAML. `None`/vazio em tudo =
    fluxo legado, byte a byte (mesmas seeds, mesmos arquivos)."""

    outputs: dict = field(default_factory=default_outputs)
    variants: dict = field(default_factory=dict)  # spec de variantes do doctype
    augmentation: dict | None = None
    dpi_weights: dict | None = None
    qwen: QwenConfig | None = None

    @property
    def needs_images(self) -> bool:
        """Sem nenhuma imagem a gravar nem export Qwen, rasterização e
        augmentation são puladas (caminho rápido só-PDF/labels)."""
        return bool(
            self.outputs["images"] or self.outputs["images_aug"]
            or (self.qwen and self.qwen.enabled)
        )


@dataclass
class RunConfig:
    doctypes: list = field(default_factory=_all_doctypes)
    count: int = 100
    seed: int = 42
    workers: int = 4
    out_dir: str = "dataset"
    split_ratios: dict = field(default_factory=lambda: {"train": 0.8, "val": 0.1, "test": 0.1})
    dpi_options: list = field(default_factory=lambda: [150, 200, 300])
    generate_geometric_variant: bool = True
    # Fração de CNPJs alfanuméricos (IN RFB 2.229/2024) nos geradores que
    # suportam o parâmetro (hoje: danfe). 0.0 = só numéricos.
    cnpj_alnum_ratio: float = 0.3
    # HTML/Markdown por amostra (--html). Só para tipos com spec em `htmlgen/`.
    html: bool = False
    # Origem da imagem: "lib_pdf" (PDF real de renderers/) ou "html" (Chromium)
    image_source: str = "lib_pdf"
    # Refazer amostras já prontas (ignora o checkpoint de meta.json)
    force: bool = False

    # --- vindos do YAML (None/vazio = comportamento legado) -------------------
    # doctype -> {"weight": float, "variants": {...}}; define o mix quando presente
    documents: dict = field(default_factory=dict)
    outputs: dict = field(default_factory=default_outputs)
    augmentation: dict | None = None
    dpi_weights: dict | None = None
    qwen: QwenConfig | None = None

    @property
    def is_mix(self) -> bool:
        return bool(self.documents)

    def sample_options(self, doctype: str) -> SampleOptions | None:
        """Opções por amostra do tipo; `None` quando nada foi pedido via YAML."""
        variants = (self.documents.get(doctype) or {}).get("variants", {})
        opts = SampleOptions(
            outputs=dict(self.outputs), variants=variants, augmentation=self.augmentation,
            dpi_weights=self.dpi_weights, qwen=self.qwen if self.qwen and self.qwen.enabled else None,
        )
        legacy = (
            not variants and self.augmentation is None and self.dpi_weights is None
            and opts.qwen is None and opts.outputs == default_outputs()
        )
        return None if legacy else opts
