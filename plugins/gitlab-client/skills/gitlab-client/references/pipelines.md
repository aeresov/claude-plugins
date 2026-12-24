# Pipelines (GitLab 15.x)

CI/CD through `gl`. Reads are free; retry/cancel/trigger are **go-and-report** writes — run them, then report the resulting id, status, and `web_url`. Playing a manual job, or retrying one that deploys, is **confirm-first**. No merging, no deleting, no log erasing (exit 3).

## Find the pipeline

Latest pipelines for a branch:

```bash
gl api GET /projects/:project/pipelines ref=main order_by=updated_at sort=desc per_page=5 --fields id,status,source,sha,created_at,web_url
```

Or just the newest one: `gl api GET /projects/:project/pipelines/latest ref=main`. Other list filters: `status=`, `source=`, `sha=`, `updated_after=`.

For an MR, don't list — read `head_pipeline` from the MR object (see merge-requests.md). Single pipeline:

```bash
gl api GET /projects/:project/pipelines/<id> --fields id,status,ref,sha,duration,web_url,user.username,yaml_errors
```

`failed` without a single job → read `yaml_errors`: the CI configuration was invalid, and GitLab says what is wrong with it only there (the list endpoints leave the field out).

**Child pipelines never appear in the list** on 15.x — reach them through bridges (below). The single-pipeline and jobs endpoints do accept child ids.

## Jobs and stages

```bash
gl api GET /projects/:project/pipelines/<id>/jobs --all --fields id,name,stage,status,failure_reason,allow_failure,duration,web_url
```

- Failed only: add `'scope[]=failed'`. Superseded attempts: add `include_retried:=true`.
- `failure_reason` tells a failing script (`script_failure`) from everything else, e.g. `runner_system_failure`, `stuck_or_timeout_failure` (no runner took it, or it hung), `job_execution_timeout`. A job that never got a runner has an empty log.
- There is no stages endpoint — group the jobs by `stage` yourself (they come back ordered by id desc, not stage order).

Bridges (trigger jobs → child / multi-project pipelines):

```bash
gl api GET /projects/:project/pipelines/<id>/bridges --fields id,name,stage,status,failure_reason,downstream_pipeline.id,downstream_pipeline.project_id,downstream_pipeline.status,downstream_pipeline.web_url
```

Recurse with `downstream_pipeline.id` as an ordinary pipeline id **in the project it belongs to**: GitLab looks a pipeline or job up only inside the project in the URL, and a multi-project pipeline lives in another one. Pass the id as `--project`; it is right for child pipelines too:

```bash
gl api GET /projects/:project/pipelines/<downstream id>/jobs --project <downstream project_id> --all --fields id,name,stage,status,failure_reason
gl log <job_id> --project <downstream project_id> --sections
```

- `downstream_pipeline` is `null` → none was created. On a failed trigger job, `failure_reason` says why, e.g. `insufficient_bridge_permissions`, `downstream_bridge_project_not_found`. With `downstream_pipeline_creation_failed` GitLab gives the details only in the UI: hover over the trigger job in the pipeline graph (the pipeline's `web_url`).
- A trigger job without `strategy: depend` is `success` once the downstream pipeline exists: that one can fail while this pipeline is green.

## Logs

Never dump a log you haven't sized. Narrow in three steps:

```bash
gl log <job_id> --sections                                        # runner sections, line counts, durations
gl log <job_id> --section step_script --tail 80                   # the part that ran the script
gl log <job_id> --grep 'error|failed|exception|traceback' -C 3    # targeted search with context
```

`gl` downloads the trace on every call until the job has ended, then caches it, so no `--refresh` is needed while a job runs. After an erase, `--refresh` fetches it again. Size caps: the runner truncates at 4 MB by default, the instance at 100 MB — a silent cut-off mid-log is usually the runner cap.

## Retry / cancel (go and report)

```bash
gl api POST /projects/:project/jobs/<id>/retry
gl api POST /projects/:project/jobs/<id>/cancel
gl api POST /projects/:project/pipelines/<id>/retry
gl api POST /projects/:project/pipelines/<id>/cancel
```

- **Confirm first when a deploy would run again:** a job that deploys, going by its name and stage, or a pipeline in which one failed or was canceled (see below). What a pipeline retry covers: `gl api GET /projects/:project/pipelines/<id>/jobs --all --fields id,name,stage,status 'scope[]=failed' 'scope[]=canceled' 'scope[]=skipped'`. The skipped ones start by themselves once the jobs before them pass, after a job retry too: if one of them deploys, say so in your report.
- Job retry creates a **new job id** (report it); the old job keeps its status (`failed`) and disappears from the pipeline's job list unless `include_retried:=true`. A trigger job can't be retried through the API (404), and a pipeline retry doesn't rerun it either. If its downstream pipeline exists, retry that one, in its own project (with `strategy: depend` the trigger job then follows it again, and the upstream jobs skipped behind it run once it passes); if none was created, trigger a new pipeline. Retry is also refused with **403 `Job is not retryable`** for a manual job that has never run (play it instead) and for a job that was already retried/re-played (retry the newest attempt).
- Pipeline retry reruns the failed/canceled jobs and **keeps the same pipeline id**. A manual job among them doesn't run: it goes back to `manual` under a new id. To run it, retry that job instead, or play the new one (confirm first). List the jobs again before you report.
- Pipeline cancel may return 200 with nothing actually cancelled — re-fetch the status before reporting.
- 403 here = role below Developer, or a protected branch.

## Play a manual job (confirm first)

A job is manual because someone is meant to decide when it runs; often it deploys to production, and the job object doesn't say so on 15.x. Look it up, show the user the project, its name, stage and id, the ref and every variable (format: safety-perimeter.md), and start it only after an explicit yes. A request to "finish the pipeline" or "get it green" is not one.

```bash
gl api GET /projects/:project/jobs/<id> --fields id,name,stage,status,ref,pipeline.id,web_url
gl api POST /projects/:project/jobs/<id>/play job_variables_attributes:='[{"key":"DEPLOY_ENV","value":"staging"}]'
```

- `job_variables_attributes` is optional and only works on a job that is still `manual`.
- Playing a manual job that already **finished** creates and runs a **new** job (verified on 15.2.5), so `play` means "run it now", not a no-op on completed jobs.
  - It runs with the variables of the earlier run. GitLab 15.x ignores the ones you pass, without an error, and doesn't show the old ones. Say so when you ask. For other values, trigger a new pipeline and play its job, but tell the user first: it runs the branch's current commit, which may not be this job's (compare the pipelines' `sha`), and starts all its automatic jobs.
  - The answer describes the **old** job (`success`, the old log). Find the new one by its name with `gl api GET /projects/:project/pipelines/<pipeline.id>/jobs --all --fields id,name,status,web_url` and report that. For a job that was still `manual`, the answer is the job itself.
- A manual **trigger job** is a 404 on `GET /jobs/<id>`. Read it from its pipeline: `gl api GET /projects/:project/pipelines/<id>/bridges --all --fields id,name,stage,status,ref,web_url`. `play` works on its id while it is `manual` and ignores variables. It starts a pipeline in the downstream project: say that when you ask.

## Trigger (go and report)

```bash
gl api POST /projects/:project/pipeline ref=main variables:='[{"key":"RUN_E2E","value":"1"}]'
```

The path is **singular** (`/pipeline`, not `/pipelines`). Echo the ref and every variable back to the user when reporting. The new pipeline's `source` is `api`.

## Test reports

Needs jobs with `artifacts:reports:junit`. Summary first:

```bash
gl api GET /projects/:project/pipelines/<id>/test_report_summary --fields total
```

The full report is large — stream it to a file (`--out` and `--fields` don't combine) and grep it:

```bash
gl api GET /projects/:project/pipelines/<id>/test_report --out /tmp/report.json
grep -n '"status": "failed"' /tmp/report.json
```

## Artifacts

```bash
gl artifacts <job_id> --list                    # download archive (cached) and list entries
gl artifacts <job_id> --file reports/junit.xml  # one file, no archive download
gl artifacts <job_id> --extract DIR
```

By ref, when you don't have a job id:

```bash
gl artifacts --ref main --job build --list
```

`--ref` takes a branch or tag only (SHAs rejected) and searches only the **latest successful** pipeline — a red pipeline's artifacts need the job id. Stop expiry:

```bash
gl api POST /projects/:project/jobs/<id>/artifacts/keep
```

## Status vocabulary

Jobs: `created` `pending` `running` `failed` `success` `canceled` `skipped` `waiting_for_resource` `manual`. Pipelines add `preparing` and `scheduled`. Don't filter on values from newer GitLab versions — 15.x rejects or ignores them.
