# Example inputs

These files are synthetic interface examples, **not official cases or answers**.

- `case.example.json`: example `case_id` and output contract.
- `slide_plan.example.json`: a five-slide plan (title, methods, figure, table, conclusion) showing all main fields.
- `example_run_summary.md`: observed output from a temporary synthetic run of the same pipeline (no binary files are kept here because the submitted package must remain text-only).

`slide_plan.example.json` references `fig_example.png`. The binary image is intentionally not included in the submitted package; at runtime use the actual figure extracted from the paper (`paper_source.json` assets) or any permitted source image. The selftest creates a synthetic PNG in a temporary directory to exercise the figure path.
