#!/bin/bash
#SBATCH --job-name=s610
#SBATCH --account=cmsc828-class
#SBATCH --partition=gpu-a100
#SBATCH --gres=gpu:a100:1
#SBATCH --cpus-per-task=4
#SBATCH --mem=48G
#SBATCH --time=03:00:00
#SBATCH --array=1-8
#SBATCH --output=logs/s610_%a.out
unset PYTHONPATH
cd $SLURM_SUBMIT_DIR
~/.venvs/quant/bin/python s610_gpu.py --panel panel.parquet --gens 1000 --pop 8192 --chunk 2048 --seed $SLURM_ARRAY_TASK_ID --out results
