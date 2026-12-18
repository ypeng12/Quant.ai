#!/bin/bash
#SBATCH --job-name=s610r2
#SBATCH --account=cmsc828-class
#SBATCH --partition=gpu-a100
#SBATCH --gres=gpu:a100:1
#SBATCH --cpus-per-task=4
#SBATCH --mem=48G
#SBATCH --time=03:00:00
#SBATCH --array=1-20
#SBATCH --output=logs/r2_%a.out
# tasks 1-16: rolling walk-forward (test month x seed); 17-20: design / hold-out
unset PYTHONPATH
cd $SLURM_SUBMIT_DIR
i=$SLURM_ARRAY_TASK_ID
if [ $i -le 16 ]; then
  M=(2026-09 2026-10 2026-11 2026-12); m=${M[$(( (i-1) / 4 ))]}; s=$(( (i-1) % 4 + 1 ))
  ~/.venvs/quant/bin/python s610_short_gpu.py --panel panel_short_slim.parquet --mode roll --test $m --seed $s --gens 400 --out results2
else
  ~/.venvs/quant/bin/python s610_short_gpu.py --panel panel_short_slim.parquet --mode design --seed $(( i - 16 )) --gens 600 --out results2
fi
