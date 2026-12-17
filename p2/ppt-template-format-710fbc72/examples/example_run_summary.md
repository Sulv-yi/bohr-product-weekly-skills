# Synthetic example run summary

> **Example only.** This summarizes a temporary synthetic run of the package, not an official paper, template, dataset or score. The figure PNG and all PPTX/PDF/PNG outputs existed only in temporary directories and were removed.

## Example command shape

```bash
python3 scripts/build_deck.py \
  --case examples/case.example.json \
  --plan examples/slide_plan.example.json \
  --template <supplied-template.pptx> \
  --paper-source <paper_source.json> \
  --output-dir <output> --work-dir <work>
```

## Observed synthetic behavior

- Five-slide plan: title, methods, result figure, native table, conclusion.
- Generated editable `deck.pptx` with template layout inheritance, native text/table, embedded PNG/JPEG media and notes; exported `slides.pdf` with 5 pages; 5 PNG previews decoded at 1281×720.
- `deck_audit.json`: 19 checks, `all_pass=true`; measured 5 slides, 5 notes, 1 media item, native table present, 5/5 evidence quotes found in the synthetic paper source.
- Custom template run preserved theme accent colors (`#7A1F5C`, `#2A9D8F`) and DejaVu Serif/Sans theme fonts; `template` contract field pointed to `source/template.pptx`.
- Negative checks: missing evidence, mismatched quote, missing figure and `--no-render` produced `partial`/failed audit rather than success; missing template exited 2.
- `result.json` preserved the example `case_id` and `output_contract`; contract fields pointed to `deck.pptx`, `slides.pdf`, preview path list, `speaker_notes.md`, `evidence_mapping.json`, `slide_plan.json`, `source/template.pptx`, `deck_audit.json`, logs and `result.json`.
- Template-specific run also produced `template_audit.json` with template master/layout/theme byte-identity, layout membership, placeholder geometry and batch consistency checks; a mismatched template made the audit fail.

All numbers/behavior above are from synthetic tests only.
