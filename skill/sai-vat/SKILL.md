---
name: sai-vat
description: Delegate to a lower-cost agy or Codex worker. Use for any task that writes anything or needs several files read, search, research, or "sai vặt", "giao việc", "agy", "gpt", "codex", "tiết kiệm token".
---

# Sai vặt

You are the main agent: pick the task, brief the worker, check the work, answer the user. Only share material the user
allows with the worker's provider. Run `scripts/delegate.py` beside this skill by absolute path, with `--dir` the
workspace. Never call `agy` or `codex` directly.

## Run

- First delegation of a session: run `check`. On `NEW MODELS`, ask the user, then `check --ack`. Never edit
  `~/.sai-vat/config.json` without the user's yes.
- Before every delegation say one line (model, level, task), then run without asking.
- Brief: goal, starting paths, constraints, the user's preferences and rejected options.
- `--level`: `easy` (find, summarise, boilerplate), `normal` (clear feature/fix), `hard` (unclear bug, many files),
  `design` (UI), `review` (second opinion, `--skip <vendor that wrote it>`). Use the lowest that fits.
- A model the user or a memory named: `--agent gpt --model <id> --effort high` (no model fallback). A config file, if
  present, limits models and order. Without one, a Codex or Antigravity main prefers the other vendor.
- `--write` to change files, else read-only. `--image <file>`. Outside Codex: brief on stdin, `--verify "<cmd>"`,
  `--allow "<cmd>"` (agy). Antigravity from another location: `--main agy`.
- `--continue <run id>` corrects the same worker; `undo <run id>` reverts. Long jobs: run in the background and wait.
  One writer per folder.

## Codex main

Write the UTF-8 brief to a file, then run one plain command with full paths (no variables, pipes, `;`, `&`) so the
rule matches:

```powershell
python "{{DELEGATE_PY}}" run --level normal --dir "C:/code/project" --brief "C:/code/brief.md" --write
```

No `--verify` or `--allow`; run checks yourself. On failure report the message; do not read `delegate.py` to debug.

## Rules

1. Do it yourself only when you already know the answer or the brief would be longer than the edit. Batch small jobs.
2. Exit 3 = nobody available: say who is out and how big the job is, and ask. Do nothing until a yes, which covers that
   task only. No other subagents instead.
3. Unclear request: ask first. Visual work: show one small piece before the rest.
4. Never delegate secrets, customers' data, deploys, sending, payments or deletion. Heed the secret-file warning; old
   copies of changed or deleted secrets stay in the run folder for 14 days.
5. Not done until checked; the report is only a claim. Need passing checks, only expected files changed, and the diff
   read (all of it for auth, money, data, deletion or build config). UI: one small screenshot. Research: open a cited
   line. Distrust any `WARNING`.
6. Wrong result: one `--continue` with the exact error, then the other model, then ask. No silent rewrite.

## Your own tokens

Chain and trim commands; never open a whole log or big file. Do not re-read, narrate or paste worker reports. Answer:
result, what you checked, who did it, what is uncertain. Suggest a new session for unrelated work. Save one line of
memory when the user rejects a result or a model proves good or bad.
