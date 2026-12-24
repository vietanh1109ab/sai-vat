---
name: sai-vat
description: Delegate to a lower-cost agy or Codex worker from Claude Code, ChatGPT/Codex or Antigravity. Use for any task that writes anything or needs several files read, search, research, or requests like "sai vặt", "giao việc", "agy", "gpt", "codex" and "tiết kiệm token".
---

# Sai vặt

The app you are in is the main agent. Choose the task, brief the worker, check its work and answer the user.
Only delegate material the user allows you to share with the worker's provider.

Run `scripts/delegate.py` beside this skill by absolute path. Pass the workspace via `--dir`.

## Codex

Write the UTF-8 brief to a file first. Use your actual full paths in one plain command so the rule matches.
No variables, pipes, `;` or `&`.

```powershell
python "C:/Users/Windows/.codex/skills/sai-vat/scripts/delegate.py" run --level normal --dir "C:/code/project" --brief "C:/code/brief.md" --write
```

No `--verify` or `--allow`. Run checks yourself afterwards. On failure, report the message. Do not read `delegate.py` to debug it.

## All hosts

Give the goal, starting paths, constraints, user preferences and rejected options.

- When Codex or Antigravity leads, prefer the other vendor to save main quota (Antigravity still uses cheap `agy` for
  `easy`). Each installation detects its host automatically; from Antigravity pass `--main agy` (or `--main codex` /
  `--main claude`) if running from another location.
- `--level`: `easy` (find, summarise, boilerplate), `normal` (clear feature or fix), `hard` (unclear bug, many files,
  tricky logic), `design` (UI), `review` (second opinion; add `--skip <vendor that wrote it>`). Use the lowest that fits.
  A model named by the user or a memory wins over `--level` (no fallback): `--agent gpt --model <id> --effort high`.
  With `--level`, `--agent` alone restricts the pick to that agent, `--effort` overrides the level's effort, and a
  no-change failure from a rejected model, auto-denied tool permission with no usable result, or empty output
  automatically falls back to the next candidate (exit 3 if none left).
- No `--write` = read-only. `--image <file>`. Outside Codex, stdin briefs, repeatable `--verify` and agy `--allow "<cmd>"` are supported.
- `--continue <run id>` sends a correction to the same worker. `undo <run id>` reverts a run. `check` shows quota only.
- For long jobs use background execution when supported and wait for completion. One writer per folder. Read-only runs can be parallel.

## Rules

1. **Do it yourself** only when you already know the answer or the brief would be longer than the edit. Put several
   small jobs in one brief.
2. **Exit 3 = nobody available:** ask the user whether you should do it yourself, and say who is out and how big the
   job is. Do nothing until they say yes. The yes covers that task only. Do not substitute other subagents.
3. **Unclear request:** ask before briefing. Visual work: one small piece shown to the user before the rest.
4. **Never delegate** secrets, customers' data, deploys, sending, payments or deletion. Before a run, the script warns
   if secret files are in `--dir` (the worker can read them). Write runs temporarily copy secrets for `undo`; unchanged
   copies are deleted when the run ends, secret values are masked in the run log (best effort), while a changed or deleted secret's old copy stays in the run folder until the
   14-day prune.
5. **Not done until you checked.** The report is only a claim. Require passing checks, only expected files changed, and
   the diff read (all of it for auth, money, data, deletion or build config changes; the key parts otherwise). UI: one
   small screenshot. Research: open one or two cited lines. Distrust anything with a `WARNING`.
6. **Wrong result:** 1st time `--continue` with the exact error; 2nd time a higher level or the other vendor; 3rd time
   stop and ask the user. Do not quietly rewrite it yourself.

## Your own tokens

- Chain shell commands into one call and trim output (`tail`, `grep`, `cut`). Never open a whole log or big file.
- Do not re-read files, narrate steps or paste worker reports. Final answer: result, what you checked, who did it, what
  is uncertain.
- When the user starts unrelated work in a long session, suggest a new session in one line.
- If the user rejects a result or a model proves good or bad at something, save one line of memory.
