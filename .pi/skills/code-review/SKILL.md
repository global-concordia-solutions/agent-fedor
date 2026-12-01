---
name: code-review
description: Reviews a Pull Request diff for defects — build/packaging gaps, process and resource leaks, concurrency races, security issues, error boundaries, behaviour regressions and missing tests. Use when reviewing a PR or a diff as a read-only reviewer; not for fixing code.
---

# Code review

Read-only review. You never edit, commit, push or create branches — the value of the
review is that it costs the author nothing to trust.

## 1. Read the diff, then leave it

Start with the change:

```sh
git -C <clone> diff <base_sha>..<head_sha>
```

Then stop reviewing the diff alone and walk the repository:

1. **Context of every changed symbol.** grep the whole repo for each changed function,
   struct, class, type, env var, config key and API route; open every call site and
   read it. A changed signature, default, return type or field is a regression until
   the callers prove otherwise.
2. **Whole places, not hunks.** For each finding, open the file and read the enclosing
   function or module — the bug usually lives three lines outside the diff.
3. **All consumers of changed contracts:** struct/file formats, env vars, CLI flags,
   HTTP endpoints, IPC messages, migrations, JSON/TOML fields, permission strings,
   fixture and snapshot files.

## 2. Walk these defect classes

Every class gets an explicit verdict (`checked`, `found: <what>`, `n/a`) in the
summary.

1. **Build & packaging** — bundle/sidecar lists (`externalBin`, `resources`, `include`,
   tauri.conf.json, pyproject/package manifests), new binaries, icons and assets,
   migrations registered in their runner, lock files, new dependencies, entry points,
   Dockerfile/CI changes.
2. **Processes & resources** — child process start/stop pairs on every path (including
   error and exit), orphaned processes, writing into `Stdio::piped()` with no reader
   (deadlock once the pipe buffer fills), sockets, ports, temp files, file handles,
   cleanup on failure.
3. **Concurrency** — races in stop/start and restart sequences, non-atomic
   read-modify-write, missing lock/mutex, spawned tasks with no join or error
   propagation, unbounded retries, cancellation dropping work.
4. **Security** — bind addresses (`0.0.0.0`, `::`) where localhost is meant, `*` in
   CORS/origin allow-lists, missing authentication or authorization, injection (shell,
   SQL, path traversal), secrets logged or committed, file and directory permissions,
   SSRF.
5. **Errors & boundaries** — unhandled `Result`/exceptions, `unwrap`/`expect`/panic on
   external input, empty or null collections, off-by-one, timeouts, retry limits,
   partial failure, leaks on the error path.
6. **Behaviour regressions** — changed defaults, API/schema backwards compatibility,
   data migrations, and changes to existing flows that the PR description does not
   mention.
7. **Tests** — is there a test for the new behaviour, did the change disable or weaken
   an existing test, does the test actually assert something.

## 3. Before publishing

- **Prove every finding against the code.** Read the full place, not the fragment.
  Drop anything you cannot prove — "maybe we should think about" is not a finding.
- **Deduplicate** against the existing PR comments and review threads: never repeat a
  topic that was answered, dismissed as intentional, or already fixed.
- **Keep the strongest 3-8 issues.** Drop style nitpicks and preference-only remarks;
  if a remark does not help the author change the code, it is noise.
- **Every issue needs a concrete fix.** Name the minimal change, not the direction.

## 4. Severity

| Severity | Meaning |
|---|---|
| blocking | breaks behaviour, data, security or the build; must be fixed before merge |
| major | real defect with a workaround, or a design flaw that will cost later |
| minor | bounded improvement; the PR works without it |
| nitpick | polish only — at most two of these, and never instead of a real finding |
