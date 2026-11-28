Mutation fixture (T8.3). The fix changes one line of `bump`; the scorer must find exactly
4 valid mutants on it (`>` to `>=`, `+` to `-`, `1` to `2`, `return` to `pass`).
`strong.patch` kills 4 of 4; `weak.patch`, which only checks the bug's wrong answer is
gone, kills 1 of 4 (the `>=` mutant). `label` sits outside the fix region.
