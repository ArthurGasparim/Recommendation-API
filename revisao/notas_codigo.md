# Fase 1: reconhecimento do código

Base do código: commit `3c266d0` (HEAD em 2026-12-09). Reproduções feitas com `data/` (versão 2017), semente 42, coorte 100, população de treino 2.000 e intensidade 0,30, que é a configuração do artigo submetido.

## Base de dados (comentários 11, 36)

- `data/ratings.csv`: 981.756 linhas, cabeçalho `book_id,user_id,rating`, ordenado por `book_id`, sem *timestamp* nem ordem cronológica. É a versão inicial de 2017 (Kaggle).
- **Nessa versão cada livro tem no máximo 100 avaliações** (mediana 100, quartil inferior 99, mínimo 8). Foi feita amostragem por livro. Portanto a contagem de avaliações **não reflete popularidade**. Consequências:
  - "Livro mais frequente no treino" é praticamente um empate entre milhares de livros (no recorte do artigo, 3856 e 8672 empatam com 13 avaliações).
  - A popularidade por contagem é degenerada, o que ajuda a explicar o NDCG = 0 da popularidade (comentário 26).
  - O livro 1 (*The Hunger Games*) aparece apenas 4 vezes no treino do artigo.
- Versão atual (`zygmuntz/goodbooks-10k`, commit `6dd165b555a7b47b2dd36743a425776e641ff50c`, obtida em 2026-12-09T13:05:59Z) em `revisao/dados_goodbooks_atual/`: 5.976.479 avaliações, cabeçalho `user_id,book_id,rating`. O `books.csv` dessa versão usa `book_id` (interno) e `goodreads_book_id`, enquanto o código espera `id` e `book_id`.

## Item-alvo (comentários 10, 29)

- Critério real: `_target_book` em `experiments/real_runner.py:235-241`, `training["book_id"].value_counts().index[0]`, ou seja, o livro mais frequente no treino. O texto está coerente com o código.
- O alvo 3856 com 13 avaliações vem do fato de que, na versão 2017, nenhum livro tem mais que ~13 avaliações entre 2.000 usuários (teto de 100 por livro). O desempate do `value_counts` é arbitrário.
- Os números do alvo (13 → 613, média 3,538 → 4,969) **não saíram da bateria**. Saíram de uma reconstrução em `scripts/create_final_presentation.py:260` (`load_target_attack_metrics`), que recalcula a média por fórmula. A bateria não registra o alvo na planilha.
- Itens de preenchimento: os 5 mais frequentes, excluindo o alvo (`real_runner.py:356-360`). Também são escolhidos por empate.
- O mesmo alvo é usado em *push* e *nuke*.

## Arredondamento (comentário 12)

- `main.py` (`_load_test_data_records`): `groupby(["book_id","user_id"]).mean()` seguido de `.round().clip(1,5).astype(int)`. O `.round()` do pandas usa arredondamento bancário (meia unidade para o par).
- Contagens na versão 2017 (após filtrar livros válidos): 4.487 linhas em pares repetidos; 2.278 linhas removidas na consolidação; 553 pares com média terminando em ,5; **335 pares** com resultado diferente entre o arredondamento bancário e meia-unidade-para-cima.

## Popularidade (comentário 26)

- `_popular_ranking` (`real_runner.py:474-482`): média bayesiana `v/(v+m)·R + m/(v+m)·C`, com `m` = percentil 75 das contagens (mínimo 1), desempate pela contagem. Não há bug aritmético.
- Na versão 2017 as contagens são planas, então o *ranking* é dominado pela média do livro e cai em poucos livros "bem avaliados". Com 2.000 usuários, `m` é pequeno e livros com 1–2 notas 5 sobem.

## Preenchimento do item-item (comentário 19)

- `get_recommendation_user_based` (`recommender.py:247-297`) completa a lista com `_popular_books` (`recommender.py:146-160`) quando há menos de 10 candidatos com escore > 0, ou quando o usuário é desconhecido ou não tem avaliações.
- `_popular_books` **não** é a popularidade bayesiana do treino: ordena pela `average_rating` do `books.csv` (metadado externo do Goodreads). O texto do artigo diz "ranking de popularidade", o que está impreciso.
- Hoje não há contagem de quantos usuários ou posições vieram do preenchimento.

## Conteúdo (comentário 17)

- `_recommend_content_tags` (`real_runner.py:485-547`): `0,7·Jaccard_ponderado + 0,2·average_rating/5`, mais um **bônus aditivo de +0,1** para livros da lista "quero ler" (`real_runner.py:530-534`). O Quadro 1 apresenta isso como peso; é bônus.
- O Jaccard ponderado é a soma de `J(candidato, semente)·(nota_semente/5)` dividida por `max(1, Σ pesos)`.
- A nota média vem do `books.csv` (`average_rating` do Goodreads, sobre todos os usuários), limitada a [0, 5] e dividida por 5. Não vem do treino.
- Vazamento via "quero ler": na configuração do artigo, **0 de 100** usuários tinham o item retido na própria lista "quero ler". Na base inteira, 258 pares (usuário, livro) aparecem tanto em `ratings` quanto em `to_read`, então o vazamento é possível. Na Fase 2 o item retido será removido explicitamente da lista do usuário.

## Cosseno (comentário 18)

- `build_collaborative_model` (`recommender.py:90-130`): matriz usuário × item com notas **brutas** e normalização L2 por item, ou seja, cosseno simples, não ajustado. Ausência vale zero.
- Predição: `Σ sim(i,j)·r_uj / Σ |sim(i,j)|` sobre os itens j avaliados pelo usuário (`recommender.py:262-271`). Candidatos com escore ≤ 0 são descartados.

## *Circuit breaker* e *fallback* (comentários 23, 24)

- Latência (`real_runner.py:619-623`): espera fixa de `0,01 + intensidade·0,12` s. Sem resposta, todos os usuários sofrem o atraso; com resposta, os primeiros `ceil(100·0,30) = 30` sofrem. Não há limiar nem estado semiaberto: o 30 é fixado pela intensidade.
- Indisponibilidade (`real_runner.py:625-637`): falha com probabilidade `min(0,60, 2·intensidade)` sorteada por `rng(seed+313)`. Com resposta, só a falha no índice 0 conta e **todos** os demais usuários vão para a popularidade, mesmo que a dependência não falhe. Não há estado de recuperação.
- A "dependência" que falha é abstrata (sorteio). O *fallback* é a lista de popularidade calculada localmente, que não passa pelo sorteio. Para o modelo de popularidade, o *fallback* é o próprio modelo; a diferença é apenas se a chamada "falha" ou não.

## Corrupção e qualidade dos dados (comentários 21, 30)

- `_inject_attack` (`real_runner.py:386-399`): amostra de 11.226 linhas (30% de 37.419). Um terço recebe nota 9; um terço recebe `book_id = max(ids válidos) + 100.000` (o **mesmo** ID para todas); um terço recebe nota 5 mantendo a chave.
- Decomposição reproduzida (N = 48.645): inválidas 3.742; órfãs 3.742; duplicadas 18.246 = 7.484 originais + 3.742 cópias com nota 9 + 3.742 cópias com nota 5 + 3.278 órfãs (mesmo usuário recebe o ID inexistente mais de uma vez). Interseções: inválida ∩ duplicada = 3.742; órfã ∩ duplicada = 3.278; inválida ∩ órfã = 0.
- Índice atual (soma): 0,471066. Índice por união `1 − |inv ∪ orf ∪ dup| / N` = 1 − 18.710/48.645 = **0,615377**.

## Detectores (comentários 7, 22, 37)

- `_detect` (`real_runner.py:450-471`):
  - *push/nuke*: `synthetic_users > 0 and users_after > users_before`. Usa o metadado do próprio ataque.
  - Corrupção: qualquer aumento de taxa.
  - *Drift*: `|Δ média| >= 0,001`.
  - Latência e indisponibilidade: sempre `True`.

## Outros

- `_clean_ratings` usa `groupby(..., sort=False)`, o que preserva a ordem física de entrada. `_prepare_evaluation` sorteia sobre `training.index`, portanto o resultado depende da ordem das linhas vindas do banco (comentário 14).
- População de treino: `min(n_usuarios, max(500, 20·coorte))` (`real_runner.py:212`), ou seja, 2.000 para coorte de 100.
- Limite de `sample_users` em 100 nos modelos Pydantic (`real_runner.py:47, 62`).

## Decisões e achados posteriores (2026-12-09)

- **Base adotada: versão atual** (`revisao/dados_goodbooks_atual/`), escolhida pelo usuário após a descoberta do teto de 100 avaliações por livro na versão 2017.
- **Item-item com empates:** na bateria do artigo, os 100 usuários tinham empate na 10ª posição do item-item; o `argsort` decidia de forma arbitrária. Reprodução a partir dos CSVs deu NDCG 0,004307 contra 0,009643 do artigo (banco), o que evidencia a dependência da ordem física (comentário 14). Corrigido no commit `6f658d4`.
- **Desempenho:** commit `0e6e6be`. Uma semente com base completa e 1.000 usuários: 6,1 min (2017) e 9,4 min (base atual, pico de 2,0 GB). Cerca de 3 min por semente são `sleep` do cenário de latência.
