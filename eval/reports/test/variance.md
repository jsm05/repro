# Run-to-run spread of A-main on Test

Three runs of the same config (`eval/configs/main.yaml`, hash 8458cf76) on the same frozen code (`eval-freeze-v1`) and the same 47 bugs. Only the model's sampling differs.

| Run | Reproduced (always-emit) | S | Gated S | WRONG_TEST | NO_TEST | INFRA_ERROR |
|---|---|---|---|---|---|---|
| `test-A` (headline) | 25 | 53.2% | 23 (48.9%) | 17 | 4 | 1 |
| `test-A-r2` | 23 | 48.9% | 22 (46.8%) | 21 | 2 | 1 |
| `test-A-r3` | 27 | 57.4% | 26 (55.3%) | 15 | 4 | 1 |

The mean is 25 of 47 (53.2%), and the range is 23 to 27, so about ±4 points. The headline is the pre-registered `test-A`, which happens to be the middle run. Any comparison smaller than about 4 points is inside this spread. That applies to the judge config: 28 of 47 against 25, McNemar p = 0.58. The INFRA_ERROR in every run is `sympy__sympy-21847`, the frozen write-then-delete bug (D-M9-3).
