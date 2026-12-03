"""CLI do gerador (PLANO_GERADOR.md secao 4.5).

    python -m pipeline.cli generate --doctype danfe --count 100 --workers 4
    python -m pipeline.cli generate --all --count 100 --html
    python -m pipeline.cli generate --config examples/configs/qwen_vl_50k.yaml
    python -m pipeline.cli export-qwen --config examples/configs/qwen_vl_50k.yaml
    python -m pipeline.cli validate --doctype danfe
    python -m pipeline.cli stats --doctype danfe
"""

from pathlib import Path
from typing import Annotated

import typer

from pipeline.config import RunConfig
from pipeline.registry import DOCTYPES

app = typer.Typer()


@app.command()
def generate(
    doctype: str | None = typer.Option(None, help="danfe|nfe_portal|dacte|damdfe|danfse|dacce|nfse_legado"),
    all: bool = typer.Option(False, "--all", help="gera todos os tipos registrados"),
    count: int | None = typer.Option(None, help="amostras (por tipo; com --config: TOTAL). Padrão 100"),
    seed: int | None = typer.Option(None, help="seed da rodada. Padrão 42"),
    workers: int | None = typer.Option(None, help="processos em paralelo. Padrão 4"),
    out: str | None = typer.Option(None, help="diretório de saída. Padrão dataset"),
    cnpj_alnum_ratio: float = typer.Option(
        0.3, help="fração de CNPJs alfanuméricos (IN RFB 2.229/2024), 0.0-1.0"
    ),
    html: bool = typer.Option(False, "--html", help="gera também HTML/Markdown (html_clean, md, html_visible, md_visible)"),
    image_source: str = typer.Option("lib_pdf", help="lib_pdf (PDF real da lib) | html (render do próprio HTML)"),
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="YAML de execução (mix de tipos, artefatos, export Qwen...)"),
    ] = None,
    force: bool = typer.Option(False, "--force", help="refaz amostras já prontas (ignora o checkpoint)"),
):
    from pipeline.batch import run_batch, run_batch_all, run_mix

    if config is not None:
        from pipeline.yaml_config import ConfigError, load_config

        if doctype or all or html or image_source != "lib_pdf" or cnpj_alnum_ratio != 0.3:
            typer.echo("Com --config, tipos/HTML/CNPJ vêm do YAML (documents:, outputs:, render:). "
                       "Só --count, --seed, --workers, --out e --force sobrescrevem o YAML.")
            raise typer.Exit(1)
        try:
            cfg = load_config(config, {"count": count, "seed": seed, "workers": workers,
                                       "out_dir": out, "force": force})
        except ConfigError as e:
            typer.echo(str(e))
            raise typer.Exit(2) from None
        run_mix(cfg)
        return

    cfg = RunConfig(
        count=100 if count is None else count, seed=42 if seed is None else seed,
        workers=4 if workers is None else workers, out_dir=out or "dataset",
        cnpj_alnum_ratio=cnpj_alnum_ratio, html=html, image_source=image_source, force=force,
    )
    if all:
        run_batch_all(cfg)
    elif doctype:
        if doctype not in DOCTYPES:
            typer.echo(f"Tipo desconhecido: {doctype}. Opções: {list(DOCTYPES)}")
            raise typer.Exit(1)
        run_batch(doctype, cfg)
    else:
        typer.echo("Especifique --doctype <tipo>, --all ou --config <yaml>")
        raise typer.Exit(1)


@app.command("export-qwen")
def export_qwen(
    config: Annotated[Path, typer.Option("--config", "-c", help="YAML com o bloco exports.qwen_vl")],
    out: Annotated[str | None, typer.Option(help="dataset já gerado (padrão: run.out_dir do YAML)")] = None,
    doctype: Annotated[list[str] | None, typer.Option(help="limita a estes tipos (repetível)")] = None,
):
    """Refaz o JSONL do Qwen-VL a partir de labels/ + images_aug/ de um dataset
    pronto, sem regenerar (trocar min/max_pixels, prompt, labels ou modelo)."""
    from export.qwen import MissingSourceError, export_qwen_from_dataset
    from pipeline.yaml_config import ConfigError, load_qwen_config

    try:
        qcfg, out_dir = load_qwen_config(config, out)
    except ConfigError as e:
        typer.echo(str(e))
        raise typer.Exit(2) from None
    try:
        info = export_qwen_from_dataset(Path(out_dir), qcfg, doctypes=doctype or None, log=typer.echo)
    except MissingSourceError as e:
        typer.echo(str(e))
        raise typer.Exit(1) from None
    typer.echo(f"{info['records']} registros, {info['fields']} campos, descartes: {info['discarded']}")


@app.command()
def validate(doctype: str, out: str = "dataset"):
    from validation.auditor import audit_doctype

    result = audit_doctype(Path(out), doctype)
    typer.echo(f"{doctype}: {result['valid']}/{result['total']} válidos")
    if result["schema_errors"]:
        typer.echo(f"  {len(result['schema_errors'])} erros de esquema")
    if result["missing_files"]:
        typer.echo(f"  {len(result['missing_files'])} referências de arquivo ausentes")
    if result.get("fiscal_errors"):
        typer.echo(f"  {len(result['fiscal_errors'])} incoerências fiscais nos XMLs:")
        for path, err in result["fiscal_errors"][:20]:
            typer.echo(f"    {Path(path).name}: {err}")


@app.command()
def stats(doctype: str, out: str = "dataset"):
    import pyarrow.parquet as pq

    path = Path(out) / doctype / "manifest.parquet"
    if not path.exists():
        typer.echo(f"Nenhum manifesto encontrado em {path}")
        raise typer.Exit(1)
    table = pq.read_table(path).to_pylist()
    n = len(table)
    avg_match = sum(r["match_rate"] for r in table) / n if n else 0.0
    typer.echo(f"{doctype}: {n} amostras, match_rate médio = {avg_match:.3f}")


if __name__ == "__main__":
    app()
