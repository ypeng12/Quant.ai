#!/bin/bash
#SBATCH --job-name=s610r3
#SBATCH --account=cmsc828-class
#SBATCH --partition=gpu-a100
#SBATCH --gres=gpu:a100:1
#SBATCH --cpus-per-task=4
#SBATCH --mem=48G
#SBATCH --time=03:00:00
#SBATCH --array=1-36
#SBATCH --output=logs/r3_%a.out
# PANEL / OPT set by the caller (sbatch --export); tasks 1-32 rolling (month x 8 seeds), 33-36 design
unset PYTHONPATH
cd $SLURM_SUBMIT_DIR
i=$SLURM_ARRAY_TASK_ID
if [ $i -le 32 ]; then
  M=(2026-09 2026-10 2026-11 2026-12); m=${M[$(( (i-1) / 8 ))]}; s=$(( (i-1) % 8 + 1 ))
  ~/.venvs/quant/bin/python s610_k_gpu.py --panel $PANEL $OPT --mode roll --test $m --seed $s --gens 500 --pop 16384 --chunk 2048 --out results3
else
  ~/.venvs/quant/bin/python s610_k_gpu.py --panel $PANEL $OPT --mode design --seed $(( i - 32 )) --gens 700 --pop 16384 --chunk 2048 --out results3
fi
