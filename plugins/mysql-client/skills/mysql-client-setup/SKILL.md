---
name: mysql-client-setup
description: "Configure mysql-client connection discovery for this project — record the command that prints the database's connection URL, write .claude/mysql-client.local.md, and add it to .gitignore. Read-only against the host and database; runs nothing privileged and never connects."
---

Resolve `../..` from this SKILL.md's directory to the absolute plugin root. Substitute that path for `<plugin-root>` in the instructions and commands below; do not assume a plugin-root shell variable is set. Stay in the folder the session is in: check 2 finds the project from there.

In Codex, select `$mysql-client:mysql-client-setup` or `$mysql-client:mysql-client-doctor`. In Claude Code, the equivalent commands are `/mysql-client:setup` and `/mysql-client:doctor`.

You are running `mysql-client-setup`: an interactive configurator. You will write **only** `.claude/mysql-client.local.md` and (if needed) a line in `.gitignore`. You will **not** run the project's `connection_cmd`, **not** connect to any database, and **not** dispatch the `mysql-investigator` agent.

First read the shared checklist at `<plugin-root>/setup-checklist.md` — it defines checks 1–6 and the remediation text. Use that text verbatim on failures.

## Flow

### 1. Prerequisite
Run check 1 (`mysql` client installed). If it fails, print its remediation text and **stop** — tell the user to re-run `mysql-client-setup` once the client is installed.

### 2. Existing settings file?
Run check 2. If it finds a file, do **not** read it — it may hold the URL itself, and reading it would put the password in the transcript. Run check 3 instead: its script prints the command without a password, or says why it can't.

Report what is there: the command, or "a URL written into the file" when the script's answer has `--url` in it. Then ask the user: *Keep as-is* / *Reconfigure (overwrite)* / *Abort*. Stop on Keep or Abort. If the file isn't in the current folder, say where it is and what it covers: everything under its `project=` folder and, if that is in the main checkout, the same folder in every worktree. Then offer a fourth answer: *Separate file for this folder*.

Settle where the file goes: overwriting → where it is. A separate file → the current folder. None yet → the `new=` folder check 2 printed, where every subfolder and worktree finds it (a bare repository has no main checkout: there the file counts only for this worktree, so say that each worktree needs its own). If that isn't the current folder, name it and let the user choose the current folder instead. `<project>` below is the folder chosen here.

### 3. Where does the connection URL come from?
The one setting, `connection_cmd`, is a command whose stdout is a `mysql://` (or `mariadb://`) URL. Ask the user — "Where does this project's MySQL connection URL come from?":

- **Build target** — "A make / just / npm / task target that prints the URL, e.g. `make infra-mysql-url`."
- **Secret store** — "A secret manager that holds the URL — Vault, AWS Secrets Manager, 1Password, SOPS."
- **A URL you have** — "You have the URL string itself. It goes into a private file that you create; don't paste it here."
- **Other** — "Any other command whose stdout is the URL."

### 4. Assemble `connection_cmd`
Open `<plugin-root>/skills/mysql-client/references/local-settings.md` and show the user the example matching their answer. Ask for the specifics — the target name, secret path, etc. — and assemble the final `connection_cmd`. Restate it and confirm before writing.

For *A URL you have*, never ask for the URL: whatever the user types here ends up in the transcript. Show them the two commands from that section, with a file name that fits the project, to run in their own terminal. The command is then `cat` and that file. If the URL lands in the chat anyway, don't repeat it. Say that it is in this conversation's transcript now, that changing the password is the way to undo that, and go on with the file.

Enforce while assembling:

- The command's **stdout must be a single `mysql://` or `mariadb://` URL** — nothing else. No INI body, no log lines. For a build target, make sure the recipe is silent and add `--no-print-directory` (or the tool's equivalent) so only the URL is printed.
- The command always runs in `<project>`, so relative paths and `make` targets are relative to that folder.
- Record the command **verbatim** — exactly as the user runs it to get their URL, concrete environment values and all (`ENV=dev`, `AWS_PROFILE=…`). Don't parametrize it or invent env-var placeholders. The settings file is gitignored, per-developer, and re-read every turn, so pointing at a different environment later is just editing this one line.
- No password in the command itself. What the command *prints* is safe: the plugin pipes the URL straight through its bundled converter into a mode-600 file in a private per-user directory, deleted after each turn, so it reaches neither a command line nor the transcript.

### 5. Write `<project>/.claude/mysql-client.local.md`
Create the `.claude/` directory if needed. If the client won't overwrite a file it hasn't read, don't read it: write the new one beside it as `mysql-client.new.local.md`, and only when that has worked put it in place with `mv -f '<the new file>' '<the old file>'` (the user has agreed to replace it). So the old file is never gone before there is a new one. If the client refuses to write there (a session confined to its worktree), use the top of this worktree instead (`git rev-parse --show-toplevel`), which is `<project>` from then on. Then the summary has to say: the file goes away with the worktree unless the user copies it to the main checkout; a file already in the main checkout is unchanged and still applies everywhere else; and the command now runs in the worktree, which has no gitignored files, so one that reads such a file by a relative path (`.env`, or a `make` target that loads it) needs the absolute path until the settings file is in the main checkout. Single-line command:

```markdown
---
# Generated by mysql-client-setup. Edits take effect immediately — no restart.
# connection_cmd stdout must be a mysql:// or mariadb:// URL.
connection_cmd: <value>
---

# Project DB notes (for humans — not read by the plugin)

What this points at, which secret store, who to ping when it breaks.
```

Multi-line command — use a YAML block scalar:

```markdown
---
connection_cmd: |
  <line 1>
  <line 2>
---

# Project DB notes (for humans — not read by the plugin)
```

### 6. `.gitignore`
Run check 2 again, which now finds the file just written, then check 6. On `no`, append `.claude/*.local.md` to `<project>/.gitignore` (create it if absent) and run check 2 once more: it should say `yes` now. On `tracked`, append the line too if it is missing, and print check 6's text for `tracked`; the user has to untrack the file. On `yes`, say it is covered and change nothing. On `unknown`, append the line if it is missing.

### 7. Summary
Print the path written and the command. End with: "Done. The skill re-reads this file every turn — no restart needed. Run `mysql-client-doctor` to verify the URL resolves and the connection actually works."
