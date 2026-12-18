#!/usr/bin/env python3
"""Human-labeled sentiment baseline: ProsusAI/finbert on each event's latest headline -> DATA/finbert.npy
(columns: positive, negative, neutral probabilities). Run with ~/.venvs/news-alpha/bin/python."""
import os
from pathlib import Path
import numpy as np
import pandas as pd
import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

DATA = Path(os.getenv("NEWS_ALPHA_DATA", Path.home() / "QuantLocal" / "news_alpha_data"))

def main():
    torch.set_num_threads(6)
    df = pd.read_parquet(DATA / "events.parquet", columns=["text"])
    # latest headline; regex=False matters: pandas treats multi-character patterns as regex, and "." matched any character
    head = df.text.str.split(" | ", regex=False).str[-1].str.split(". ", regex=False).str[0].str[:200]
    codes, texts = pd.factorize(head)
    tok = AutoTokenizer.from_pretrained("ProsusAI/finbert")
    model = AutoModelForSequenceClassification.from_pretrained("ProsusAI/finbert").eval()
    labels = [model.config.id2label[i].lower() for i in range(3)]
    out = []
    with torch.no_grad():
        for i in range(0, len(texts), 128):
            b = tok(list(texts[i:i + 128]), padding=True, truncation=True, max_length=48, return_tensors="pt")
            out.append(torch.softmax(model(**b).logits, -1).numpy())
            if i % 5120 == 0:
                print(i, len(texts), flush=True)
    p = np.vstack(out)[:, [labels.index("positive"), labels.index("negative"), labels.index("neutral")]]
    np.save(DATA / "finbert.npy", p[codes].astype(np.float32))
    print("done")

if __name__ == "__main__":
    main()
