"""Comentário 12: efeito da regra de arredondamento na versão 2017 do Goodbooks-10k.

Compara o arredondamento bancário (pandas ``round``, usado na versão
submetida) com a meia unidade para cima, floor(x + 0,5), nos pares
(usuário, livro) repetidos de ``data/ratings.csv`` (versão 2017), após
filtrar livros válidos. Grava ``revisao/resultados/arredondamento_2017.json``.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

root = Path(__file__).resolve().parents[2]
ratings = pd.read_csv(root / "data/ratings.csv")
books = pd.read_csv(root / "data/books.csv")
valid = set(books["id"] if "id" in books else books["book_id"])
ratings = ratings[ratings["book_id"].isin(valid)]
sizes = ratings.groupby(["user_id", "book_id"])["rating"].transform("size")
repeated = ratings[sizes > 1]
means = repeated.groupby(["user_id", "book_id"])["rating"].mean()
bankers = means.round().clip(1, 5)
half_up = np.floor(means + 0.5).clip(1, 5)
result = {
    "linhas_brutas": int(len(ratings)),
    "linhas_em_pares_repetidos": int(len(repeated)),
    "pares_repetidos": int(len(means)),
    "linhas_removidas_na_consolidacao": int(len(repeated) - len(means)),
    "pares_com_media_terminada_em_meio": int(((means * 2) % 2 == 1).sum()),
    "pares_com_resultado_diferente": int((bankers != half_up).sum()),
}
(root / "revisao/resultados").mkdir(parents=True, exist_ok=True)
(root / "revisao/resultados/arredondamento_2017.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
json.dump(result, sys.stdout, indent=2)
