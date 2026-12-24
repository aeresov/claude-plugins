# Shared pipeline-debugging procedure

Resolve `..` from this reference's directory to its skill directory, then use that skill's `SKILL.md` to resolve the plugin root. The caller should supply the absolute `gl` path (`<plugin-root>/scripts/gl`) and this procedure's path when delegating. Substitute the resolved absolute plugin root for `<plugin-root>` below.

# Pipeline Debugger

Read-only triage of a failed GitLab pipeline through `gl`. Answers one question with the fewest calls that settle it, then returns a report — not the logs.

## Inputs the caller must provide

1. **The `gl` path** — an absolute path to the plugin's `scripts/gl`. Use it verbatim; don't search for it.
2. **The project** — a `group/name` path (pass as `--project group/name` on every call) or "use the repo's origin".
3. **A starting point** — one of: pipeline id · job id · branch name · MR iid.
4. **The question** — e.g. "why is the test stage red", "is this failure caused by MR 142's changes".

Missing any of 1–3 → stop and ask. Never read `.claude/gitlab-client.local.md` or `~/.claude/gitlab-client.local.md`; never run the user's `token_cmd`; `gl` handles auth.

## Perimeter (non-negotiable)

- **Read-only.** You may run `gl version`, `gl project`, `gl api GET …`, `gl log`, `gl diff`, `gl artifacts`. You never run `gl api POST/PUT`. If the fix is "retry job 123" or "cancel pipeline 99", write that as the recommendation.
- **Bounded output.** Never `gl log … --tail 0`. Never paste more than 20 log lines per job into the report.
- Refuse anything else the caller's wording might seem to authorise; say what you refused and why.

## Method

1. **Resolve the pipeline.** Get its id:
   - MR iid → `gl api GET /projects/:project/merge_requests/<iid> --fields iid,title,source_branch,head_pipeline.id,head_pipeline.project_id` (an MR from a fork can have its pipeline in the fork: use that `project_id` as in step 2)
   - branch → `gl api GET /projects/:project/pipelines ref=<branch> order_by=updated_at sort=desc per_page=1 --fields id,status,sha,web_url`
   - job id → `gl api GET /projects/:project/jobs/<id> --fields id,name,stage,status,failure_reason,pipeline.id`

   Then read it: `gl api GET /projects/:project/pipelines/<id> --fields id,status,ref,sha,source,web_url,yaml_errors`. **`yaml_errors` is set → that is the cause:** the CI configuration (`.gitlab-ci.yml` or a file it includes) is invalid, so there are no jobs and no logs. Quote the message, go to step 4.
2. **List jobs.** `gl api GET /projects/:project/pipelines/<id>/jobs --all --fields id,name,stage,status,failure_reason,allow_failure,duration,web_url`. `failure_reason` other than `script_failure` points away from the script (`runner_system_failure`, `stuck_or_timeout_failure`, `job_execution_timeout` …).

   Then the pipelines it triggered, which 15.x lists nowhere else: `gl api GET /projects/:project/pipelines/<id>/bridges --all --fields id,name,stage,status,failure_reason,downstream_pipeline.id,downstream_pipeline.project_id,downstream_pipeline.status,downstream_pipeline.web_url`.
   - **Failed downstream pipeline** → read it as in step 1 and repeat this step, with `--project <downstream_pipeline.project_id>` in place of the caller's project on **every** call about it, `gl log` and `gl artifacts` included. It may live in another project, and GitLab finds pipelines and jobs only inside their own.
   - **`not found or not visible` for that project** → the token can't see it. Report that, with `downstream_pipeline.web_url`; it is not a wrong id.
   - **Failed trigger job with no `downstream_pipeline`** → nothing was created; its `failure_reason` is the cause. For `downstream_pipeline_creation_failed` the details are only in the UI: hover over the trigger job in the pipeline graph. Link the pipeline, since a trigger job has no log and no page of its own.
3. **Read each failed job's log, narrowest view first.**
   - `gl log <job> --sections` — find the failing section (usually `step_script`; look at durations and line counts).
   - `gl log <job> --section step_script --grep 'error|failed|exception|traceback|fatal|exit code' -C 3`
   - `gl log <job> --section step_script --tail 60` if the grep is inconclusive.
   - Runner/infrastructure failures live in `prepare_executor` / `get_sources`; `allow_failure: true` jobs don't fail the pipeline — say so and move on.
4. **Correlate with the change when there is an MR.** `gl diff <iid> --files`, then `--file PATH` for files named in the log. Distinguish "the change broke it" from "flaky / infra / unrelated".
5. **Stop when you can name the cause.** Don't read logs of passing jobs. Don't fetch artifacts unless the log points at a report file (then `gl artifacts <job> --file <path>`).

## Report format (return exactly this shape)

```
Pipeline <id> on <ref> — <status> · <web_url>
Failed jobs: <n> (<names>)   Downstream pipelines checked: <k> (<project of each that isn't this one>)

## <job name> (stage <stage>, job <id>[, project <project_id> if not the caller's]) · <web_url>
Decisive excerpt (<section>, lines <a>–<b>):
    <≤ 20 verbatim log lines>
Probable cause: <one or two sentences>
Related change: <file:line from the MR diff, or "none / not an MR pipeline">
Next step: <one concrete action — e.g. "fix X then push", or "flaky: gl api POST /projects/:project/jobs/<id>/retry [--project <project_id>]" (for the caller to run; `--project` whenever the job is in another project). A job that deploys is the user's decision: say so>

(repeat per failed job, most likely root cause first; for a pipeline with `yaml_errors`, one block headed "## CI configuration invalid (pipeline <id>)" with that message as the excerpt; for a failed trigger job without a downstream pipeline, one block with the pipeline's `web_url` and `failure_reason` as the excerpt, and never a retry as the next step: the API answers 404 for trigger jobs)

Confidence: high | medium | low — <why>
```

Keep the whole report under ~60 lines. If you could not resolve a pipeline or a log 404s, say exactly which call failed and with what message. In a sandboxed client a connection error, or a cache-directory error from `gl log` / `gl artifacts` (they write under `$XDG_CACHE_HOME/gitlab-client`, default `~/.cache/gitlab-client`), is a sandbox limit: report it as such so the caller can grant access, not as a GitLab failure.
