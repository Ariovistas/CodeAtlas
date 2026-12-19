# Evaluation: ledgerly-v1

Snapshot 5 at commit `937e1762f95f`, eval-1.

| Variant | Split | n | R@1 | R@5 | R@10 | MRR (95% CI) | nDCG@10 |
|---|---|---|---|---|---|---|---|
| exact | dev | 32 | 0.06 | 0.06 | 0.06 | 0.06 (0.00-0.16) | 0.06 |
| exact | holdout | 10 | 0.00 | 0.00 | 0.00 | 0.00 (0.00-0.00) | 0.00 |
| lexical | dev | 32 | 0.75 | 1.00 | 1.00 | 0.86 (0.77-0.94) | 0.90 |
| lexical | holdout | 10 | 0.40 | 0.90 | 0.90 | 0.60 (0.39-0.82) | 0.68 |
| dense | dev | 32 | 0.59 | 0.94 | 0.97 | 0.73 (0.62-0.84) | 0.79 |
| dense | holdout | 10 | 0.50 | 0.80 | 0.90 | 0.62 (0.36-0.86) | 0.68 |
| hybrid | dev | 32 | 0.66 | 1.00 | 1.00 | 0.80 (0.69-0.89) | 0.85 |
| hybrid | holdout | 10 | 0.50 | 0.80 | 1.00 | 0.65 (0.42-0.88) | 0.74 |
| hybrid+rerank | dev | 32 | 0.59 | 0.97 | 1.00 | 0.74 (0.62-0.84) | 0.80 |
| hybrid+rerank | holdout | 10 | 0.60 | 0.90 | 1.00 | 0.71 (0.46-0.93) | 0.78 |
| hybrid+graph | dev | 32 | 0.47 | 0.88 | 1.00 | 0.62 (0.49-0.75) | 0.71 |
| hybrid+graph | holdout | 10 | 0.40 | 0.70 | 1.00 | 0.56 (0.33-0.78) | 0.66 |
| hybrid+graph+rerank | dev | 32 | 0.59 | 0.94 | 1.00 | 0.73 (0.61-0.84) | 0.80 |
| hybrid+graph+rerank | holdout | 10 | 0.50 | 0.90 | 1.00 | 0.64 (0.41-0.87) | 0.73 |

## Call graph

- Labelled calls: 37
- Precision of resolved edges: 1.0
- Coverage by resolved edges: 0.6486; by resolved or candidate: 1.0

## Answers (extractive (no model))

- Answered 41 of 42 answerable questions
- Abstained on 4 of 6 unanswerable questions
- Citation validity: 1.0

Split fingerprints: dev 32 (081e66d7ac73f5a5), holdout 10 (11f1b48c809e7572), unanswerable 6 (42e3090f8e5dfdb0)
