# Documentation

Alpha Query Monitor indexes PDF research. There is no application to install or start.

## Where things live

- `README.md` — purpose of the repo
- `docs/INDEX.md` — this page
- `docs/pdf-catalog.json` — topic categories and indexed files (source of truth)
- `AGENTS.md` — agent map, task contract, verification loop, and approval gates
- `.gitattributes` — Git LFS for PDFs and other large files

## Topics

Category names and file lists live only in `docs/pdf-catalog.json`. When adding a PDF, update `metadata.total_pdfs`, `by_category`, and `by_date` together.

## Clone

```bash
git clone https://github.com/brad446/alpha-query-monitor.git
```

## Check

```bash
python3 harness/verify.py
```

## Contributing

Follow `AGENTS.md`.
