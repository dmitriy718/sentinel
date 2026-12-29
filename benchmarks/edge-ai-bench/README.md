# edge-ai-bench

Open, PR-friendly benchmark dataset for **self-hosted Edge Vision & local AI boxes** — real street prices, AC wall watts, bus limits, and mandatory boot flags. No gated CSVs, no sponsored TOPS slides.

## Submit a Run (N100 / Mac mini M4 / RK3588 / Coral / OptiPlex / Jetson / Pi)

1. Append one row per workload/board configuration to `results.csv`.
2. Measure **AC wall watts** (Kill-A-Watt or smart plug), **not** module TDP alone.
3. Separate dense vs. sparse TOPS and state quantization (`INT4`, `INT8`, `FP16`) + context length.
4. Open a PR with the raw terminal/CSV snippet in your PR description.

## License

- Data (`*.csv`): `CC-BY-4.0`
- Helper scripts (if added): `MIT`
