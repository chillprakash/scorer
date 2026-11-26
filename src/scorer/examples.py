"""find_examples: the verified question->SQL pairs closest to a question.

v1 is TF-IDF over words and character 3-grams, in numpy: no model call, no
cost, about a millisecond. Embeddings are a measured alternative later
(evals/retrieval), kept only if they find the right pattern more often.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from functools import lru_cache
from importlib import resources

import numpy as np

STOP = {"the", "a", "an", "in", "of", "did", "does", "do", "is", "was", "what", "how", "many", "much", "and", "to", "for", "his", "her"}


def _terms(text: str) -> list[str]:
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP]
    grams = [w[i:i + 3] for w in words if len(w) > 3 for i in range(len(w) - 2)]
    return words + [f"#{g}" for g in grams]


@lru_cache(maxsize=1)
def library() -> tuple[list[dict], list[str], np.ndarray, dict[str, float]]:
    rows = [json.loads(l) for l in resources.files("scorer").joinpath("examples.jsonl").read_text().splitlines() if l.strip()]
    docs = [Counter(_terms(r["question"])) for r in rows]
    vocab = sorted({t for d in docs for t in d})
    df = Counter(t for d in docs for t in d)
    idf = {t: math.log((1 + len(docs)) / (1 + df[t])) + 1 for t in vocab}
    index = {t: i for i, t in enumerate(vocab)}
    m = np.zeros((len(docs), len(vocab)), dtype=np.float32)
    for i, d in enumerate(docs):
        for t, c in d.items():
            m[i, index[t]] = (1 + math.log(c)) * idf[t]
    m /= np.linalg.norm(m, axis=1, keepdims=True) + 1e-9
    return rows, vocab, m, idf


def find_examples(question: str, limit: int = 4) -> dict:
    rows, vocab, m, idf = library()
    index = {t: i for i, t in enumerate(vocab)}
    v = np.zeros(len(vocab), dtype=np.float32)
    for t, c in Counter(_terms(question)).items():
        if t in index:
            v[index[t]] = (1 + math.log(c)) * idf[t]
    v /= np.linalg.norm(v) + 1e-9
    order = np.argsort(-(m @ v))[:limit]
    return {"examples": [{"question": rows[i]["question"], "sql": rows[i]["sql"]} for i in order]}
