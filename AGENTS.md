# Working on Qdrant Memory

- Start with [CONTRIBUTING](CONTRIBUTING.md) and the [development checks](docs/development.md). Preserve unrelated local work and use disposable profiles and synthetic data for experiments.
- Check user control, export, migration, authorization and cost implications against the [product vision](docs/vision.md). Keep one Runtime and one writer per destination. Scope every shared operation to an active grant.
- Check the [experiment history](docs/validation/experiment-decisions.md) before changing a default. State the changed condition, freeze a baseline and acceptance gates before evaluation, and preserve failures and raw evidence.
- In documentation and PRs, identify the exact release, development commit or research artifact supporting each claim. Check both README languages when changing product claims. Use the [roadmap](docs/roadmap.md) for proposed gates. Releases, official pins and registry updates require explicit maintainer approval.
