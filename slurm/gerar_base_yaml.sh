#!/bin/bash -l
#SBATCH --job-name=mest-nfe-sintetica
#SBATCH --partition=shared         # geração é só CPU; troque se o cluster tiver outra partição
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=16         # vira o número de workers da geração
#SBATCH --mem=64G
#SBATCH --time=24:00:00
#SBATCH --output=%x_%j.out
#SBATCH --error=%x_%j.err
#SBATCH --mail-user=lucas.ocunha@ppgia.pucpr.br
#SBATCH --mail-type=END,FAIL
# Gera a base inteira a partir de UM YAML (mix de tipos, degradações, artefatos
# gravados). Uma única tarefa; tipos, seed e quantidade vêm do YAML.
#
# Uso:
#   sbatch slurm/gerar_base_yaml.sh
# O lote é retomável: se estourar o tempo ou cair, reenvie o mesmo sbatch e ele
# continua de onde parou (mesma seed, mesma pasta, mesmo YAML).
# Depois da geração, o JSONL do Qwen-VL:
#   python -m pipeline.cli export-qwen -c "$CONFIG" --out "$DATASET_DIR"

# ============================ CONFIGURAÇÃO ===================================
DATASET_DIR="/datasets/Images/nfe_sinteticas"   # onde a base será criada
CONFIG="examples/configs/nfe_realista_50k.yaml" # relativo a REPO_DIR
MAX_TENTATIVAS=5                  # reexecuções se o joblib cair no meio
REPO_DIR="/users/home/lucas.ocunha/research/Generate-Synthetic-Brazil-Documents"
CONDA_ENV="gerador"               # ambiente conda (Python >= 3.11)
WORKERS="${SLURM_CPUS_PER_TASK:-16}"
# =============================================================================

# conda e seus scripts de ativação usam variáveis não definidas: só liga
# "set -u" depois de ativar o ambiente.
source /opt/conda/etc/profile.d/conda.sh
conda activate "$CONDA_ENV"
set -euo pipefail

# Um processo por worker (joblib): evita que numpy/OpenCV abram N threads cada.
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export PYTHONUNBUFFERED=1
# O loky (padrão do joblib) recria semáforos em /dev/shm a cada worker novo e
# morre se esse diretório for limpo durante o job. Com fork eles são herdados.
export GERADOR_JOBLIB_BACKEND=multiprocessing
export PYTHONWARNINGS="ignore::FutureWarning"   # aviso do PyMuPDF (fitz), um por worker

cd "$REPO_DIR"
[[ -f "$CONFIG" ]] || { echo "erro: YAML não encontrado: $REPO_DIR/$CONFIG" >&2; exit 2; }
mkdir -p "$DATASET_DIR"
DATASET_DIR="$(cd "$DATASET_DIR" && pwd)"

# Garante que o pacote está instalado no ambiente (só na primeira vez).
python -c "import pipeline.cli" 2>/dev/null || pip install -e .

INFO="$DATASET_DIR/run_info.txt"
{
    echo "inicio:     $(date -Iseconds)"
    echo "job:        ${SLURM_JOB_ID:-local} em $(hostname)"
    echo "commit:     $(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null || echo desconhecido)"
    echo "config:     $CONFIG"
    echo "workers:    $WORKERS"
} | tee -a "$INFO"
cp "$CONFIG" "$DATASET_DIR/run_config.yaml"   # a base carrega a receita que a gerou

ok=0
for ((t = 1; t <= MAX_TENTATIVAS; t++)); do
    echo "[yaml] tentativa $t/$MAX_TENTATIVAS em $(date -Iseconds)"
    if python -m pipeline.cli generate --config "$CONFIG" --out "$DATASET_DIR" --workers "$WORKERS"; then
        ok=1
        break
    fi
    sleep 30
done

# confere o lote gerado, por tipo presente na base
if [[ "$ok" == "1" ]]; then
    for d in "$DATASET_DIR"/*/; do
        dt="$(basename "$d")"
        [[ -d "$d/metadata" ]] || continue
        python -m pipeline.cli validate "$dt" --out "$DATASET_DIR" || true
        python -m pipeline.cli stats "$dt" --out "$DATASET_DIR" || true
    done
fi

echo "fim:        $(date -Iseconds) (saida=$((1 - ok)))" | tee -a "$INFO"
du -sh "$DATASET_DIR" || true
[[ "$ok" == "1" ]]
