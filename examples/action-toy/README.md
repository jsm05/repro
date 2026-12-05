# textstats (Repro Action demo)

A tiny package with a known bug, used to demonstrate the [Repro](https://github.com/jsm05/repro) GitHub Action. Its workflow, `.github/workflows/repro.yml`, runs Repro on bug issues and comments a failing test only when Repro's gate confirms it.

Setup for your own repo:
1. Copy `.github/workflows/repro.yml` and change the install step to your project's.
2. Add a model key as a repository secret (`NVIDIA_API_KEY` for the free NVIDIA route).
3. Label an issue `bug`.

Only public code belongs on free model routes, because free tiers may train on prompts.
