# AGENTS.md

Map for coding agents in this repo. Open a linked file only when the task needs it. One verification loop is the default. Add a graph only when a later step reads an earlier step's output and the two steps can fail separately.

## Map

| Topic | Where |
| --- | --- |
| Purpose | `README.md` — PDF index for financial research. No application server. |
| Catalog | `docs/pdf-catalog.json` — topics, descriptions, file lists, `total_pdfs`. |
| Human index | `docs/INDEX.md` |
| PDF storage | `.gitattributes` — Git LFS for `*.pdf`. |
| Monitoring / risk | No calculation code. `risk-management` is a catalog topic. |
| Routes / auth | No API, dashboard, or access gate. |
| Claude Code | `CLAUDE.md` is `@AGENTS.md` only. |
| Checks | `harness/verify.py` and `harness/loop.py` |
| Verify | `python3 harness/verify.py` |
| Dead ends | `.harness/state.json` (gitignored) |
| CI | `.github/workflows/verify.yml` — same command, `contents: read` |

## Task contract

Write this before any change beyond a typo:

- goal:
- inputs:
- output:
- constraints:
- done_when:

`done_when` names a check that fails before the edit and passes after it.

## Verification loop

Evidence is `python3 harness/verify.py` exiting 0. Phrases such as "looks good" are not completion evidence.

1. Name the failing check before editing.
2. Edit inside that check's fence.
3. Re-run `python3 harness/verify.py`.
4. On failure, quote the script:

```
FAILED
EXPECTED
SAW
FENCE
DEAD ENDS
```

5. Record each distinct SAW in `.harness/state.json`. Start each goal from a fresh state file. State file keys: goal, attempt, max_attempts, dead_ends, last_saw, fence.
6. Stall when the same SAW lands twice, or after 3 attempts, then stop and escalate with the quoted block.

## Undo-price gates

Catalog, doc, and harness edits proceed when verify is green.

Human approval is required before:

- deploy, or any production or brokerage action
- live alerts or other notifications
- auth or access gates
- secrets or credentials
- deleting or migrating data, PDFs, or git history

CI stays read-only and only runs `python3 harness/verify.py`.
