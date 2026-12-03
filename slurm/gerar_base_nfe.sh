#!/bin/bash -l
#SBATCH --job-name=mest-nfe-sintetica
#SBATCH --partition=shared         # uma única partição (geração é só CPU)
#SBATCH --array=0-1                # uma tarefa por tipo em DOCTYPES (0 .. N-1)
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=16         # vira o número de workers da geração
#SBATCH --mem=64G
#SBATCH --time=24:00:00            # por tarefa
#SBATCH --output=%x_%A_%a.out
#SBATCH --error=%x_%A_%a.err
#SBATCH --mail-user=lucas.ocunha@ppgia.pucpr.br
#SBATCH --mail-type=END,FAIL,ARRAY_TASKS
# A geração é só CPU: não pedimos GPU.
#
# Uso:
#   sbatch slurm/gerar_base_nfe.sh
# Ao mudar DOCTYPES, ajuste --array=0-(N-1). Fora do Slurm (bash script.sh)
# ou sem array, todos os tipos rodam em sequência.
# O lote é retomável: se a tarefa estourar o tempo, reenvie com sbatch e ela
# continua de onde parou (mesma seed e mesma pasta).
#
# Modo YAML: com CONFIG apontando para um YAML de execução (ver
# examples/configs/), a base inteira (mix de tipos, artefatos, export Qwen-VL)
# sai de UMA tarefa; DOCTYPES/COUNT/SEED/HTML/CNPJ_ALNUM_RATIO são ignorados e
# --array deve ser 0-0 (ou removido).

# ============================ CONFIGURAÇÃO ===================================
DATASET_DIR="/datasets/Images/nfe_sinteticas"   # onde a base será criada
COUNT=50000                       # amostras por tipo (80/10/10 treino/val/teste)
DOCTYPES=(danfe nfe_portal)       # tipos a gerar (um por tarefa do array)
SEED=42                           # mesma seed, mesma base
HTML=0                            # 1 = também HTML/Markdown (usa Chromium)
CNPJ_ALNUM_RATIO=0.3              # fração de CNPJs alfanuméricos (só danfe)
MAX_TENTATIVAS=5                  # reexecuções se o joblib/loky cair no meio
REPO_DIR="/users/home/lucas.ocunha/research/Generate-Synthetic-Brazil-Documents"
CONDA_ENV="gerador"               # ambiente conda (Python >= 3.11)
CONFIG=""                         # caminho (relativo a REPO_DIR) de um YAML; vazio = modo DOCTYPES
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
# morre com "FileNotFoundError ... _SemLock" / TerminatedWorkerError(EXIT(1)) se
# esse diretório for limpo durante o job. Com fork os semáforos são herdados.
export GERADOR_JOBLIB_BACKEND=multiprocessing
export PYTHONWARNINGS="ignore::FutureWarning"   # aviso do PyMuPDF (fitz), um por worker

# Modo YAML: uma única execução; o YAML define tipos, seed, artefatos e exports.
if [[ -n "$CONFIG" ]]; then
    if [[ -n "${SLURM_ARRAY_TASK_ID:-}" && "$SLURM_ARRAY_TASK_ID" != "0" ]]; then
        echo "erro: com CONFIG use --array=0-0 (tarefa $SLURM_ARRAY_TASK_ID não tem o que fazer)" >&2
        exit 2
    fi
    mkdir -p "$DATASET_DIR"
    DATASET_DIR="$(cd "$DATASET_DIR" && pwd)"
    cd "$REPO_DIR"
    python -c "import pipeline.cli" 2>/dev/null || pip install -e .
    {
        echo "inicio:     $(date -Iseconds)"
        echo "job:        ${SLURM_JOB_ID:-local} em $(hostname)"
        echo "commit:     $(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null || echo desconhecido)"
        echo "config:     $CONFIG"
        echo "workers:    $WORKERS"
    } | tee -a "$DATASET_DIR/run_info.txt"
    cp "$CONFIG" "$DATASET_DIR/run_config.yaml"   # a base carrega a receita que a gerou
    ok=0
    for ((t = 1; t <= MAX_TENTATIVAS; t++)); do
        echo "[yaml] tentativa $t/$MAX_TENTATIVAS em $(date -Iseconds)"
        if python -m pipeline.cli generate --config "$CONFIG" --out "$DATASET_DIR" --workers "$WORKERS"; then
            ok=1; break
        fi
        sleep 30
    done
    echo "fim:        $(date -Iseconds) (saida=$((1 - ok)))" | tee -a "$DATASET_DIR/run_info.txt"
    du -sh "$DATASET_DIR" || true
    [[ "$ok" == "1" ]]
    exit $?
fi

# Escolhe o(s) tipo(s) desta tarefa.
if [[ -n "${SLURM_ARRAY_TASK_ID:-}" ]]; then
    if (( SLURM_ARRAY_TASK_ID >= ${#DOCTYPES[@]} )); then
        echo "erro: tarefa $SLURM_ARRAY_TASK_ID, mas DOCTYPES tem ${#DOCTYPES[@]} tipos" >&2
        exit 2
    fi
    MY_DOCTYPES=("${DOCTYPES[$SLURM_ARRAY_TASK_ID]}")
else
    MY_DOCTYPES=("${DOCTYPES[@]}")
fi

mkdir -p "$DATASET_DIR"
DATASET_DIR="$(cd "$DATASET_DIR" && pwd)"
cd "$REPO_DIR"

# Garante que o pacote está instalado no ambiente (só na primeira vez).
python -c "import pipeline.cli" 2>/dev/null || pip install -e .

# Um arquivo de info por tipo: tarefas do array rodam ao mesmo tempo e não
# devem escrever no mesmo arquivo.
INFO="$DATASET_DIR/run_info_${MY_DOCTYPES[0]}.txt"
[[ ${#MY_DOCTYPES[@]} -gt 1 ]] && INFO="$DATASET_DIR/run_info.txt"
{
    echo "inicio:     $(date -Iseconds)"
    echo "job:        ${SLURM_JOB_ID:-local} tarefa ${SLURM_ARRAY_TASK_ID:--} em $(hostname)"
    echo "commit:     $(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null || echo desconhecido)"
    echo "tipos:      ${MY_DOCTYPES[*]}"
    echo "quantidade: $COUNT por tipo (80/10/10 treino/val/teste)"
    echo "seed:       $SEED"
    echo "html:       $HTML"
    echo "cnpj alnum: $CNPJ_ALNUM_RATIO"
    echo "workers:    $WORKERS"
} | tee -a "$INFO"

status=0
for dt in "${MY_DOCTYPES[@]}"; do
    ARGS=(generate --doctype "$dt" --count "$COUNT" --out "$DATASET_DIR"
          --seed "$SEED" --workers "$WORKERS" --cnpj-alnum-ratio "$CNPJ_ALNUM_RATIO")
    [[ "$HTML" == "1" ]] && ARGS+=(--html)

    # O lote é retomável (amostras prontas são puladas). Se um worker do
    # loky morrer (ex.: "FileNotFoundError" no _SemLock), o Parallel aborta e o
    # manifesto não é escrito; rodar de novo continua e fecha o lote.
    ok=0
    for ((t = 1; t <= MAX_TENTATIVAS; t++)); do
        echo "[$dt] tentativa $t/$MAX_TENTATIVAS em $(date -Iseconds)"
        if python -m pipeline.cli "${ARGS[@]}"; then ok=1; break; fi
        sleep 30
    done
    [[ "$ok" == "1" ]] || status=1
    # confere o lote gerado (esquema, arquivos e coerência fiscal dos XMLs)
    python -m pipeline.cli validate "$dt" --out "$DATASET_DIR" || true
    python -m pipeline.cli stats "$dt" --out "$DATASET_DIR" || true
done

echo "fim:        $(date -Iseconds) tipos ${MY_DOCTYPES[*]} (saida=$status)" | tee -a "$INFO"
du -sh "$DATASET_DIR" || true
exit "$status"
