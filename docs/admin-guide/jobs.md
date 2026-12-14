# Jobs

The background jobs of every account are listed on the Jobs tab of the admin page: transcriptions, summaries, translations, search index updates, conversions and trims. On this tab an administrator can see whether the queues are moving, find the job of a particular user, look into a failure and retry, cancel or remove jobs.

The tab is shown to full administrators only. Group administrators do not see it, and their requests to its routes are refused with `403`.

## Queue overview

Four totals are shown at the top of the tab: jobs running now, jobs waiting, and the jobs that failed and that completed in the last 24 hours. Older ended jobs are still listed, under the period "All kept". The list is filtered by a click on a total.

Below the totals, each queue has a card:

| Queue | Jobs |
|---|---|
| Transcription | Transcription, reprocessed transcription, live recording stitch, assembly of an upload sent in parts, merge |
| Summary and translation | Summary, reprocessed summary, translation |
| Search index | Search index updates for Ask Ambrose |
| Conversion and trim | Conversion of an upload, trim of a recording, fetch of meeting-bot audio |

On each card, the running jobs are shown against the number of workers of the queue (one bar per worker), with the waiting jobs and how long the oldest one has waited, the running jobs that count as stuck, and the failures of the last 24 hours. The list is limited to the queue by a click on its card, and to the failures of the queue by a click on the failure line.

The state of the queue is named on its card:

| State | Meaning |
|---|---|
| Idle | No job runs or waits. |
| Working | Jobs run, and the queue keeps up. |
| Backlog | More than twice as many jobs wait as there are workers, or the oldest waiting job has waited more than 10 minutes. |
| Stalled | Jobs wait, no job of the queue has started or ended for 10 minutes, and a worker is free or a running job is stuck. |

A running job counts as stuck after the transcription timeout (`asr_timeout_seconds`, 30 minutes by default) in the transcription queue, and after 30 minutes in the other queues. Its time is shown in amber.

When jobs failed in the last 24 hours, their number is shown in red on the tab label. An amber dot on the label means that a queue is stalled.

A stalled queue usually means that the background workers of the application have stopped or that a service they wait for does not answer. The job and the error are named in the application log.

## Filters

The number of jobs in each state, under the other filters, is shown on the status chips above the list:

| Status | Jobs |
|---|---|
| Running | Jobs a worker is working on, including jobs that are being canceled. |
| Waiting | Jobs in line for a worker. |
| Retrying | Jobs that failed with a temporary error and wait for their next attempt. |
| Failed | Jobs that ended with an error. |
| Completed | Jobs that ended without an error. |

The other filters are the queue, the job type, the user (type part of a username and pick the account), the period (the last hour, the last 24 hours, or every job that is kept: seven days of completed jobs and the failed jobs of `job_failed_retention_hours`) and a search box for a job or a recording. In the search box, job 123 is found with `#123` or `job 123`, the jobs of recording 456 with `rec 456`, and either with a number alone. Waiting and running jobs are always included in a period, however long ago they were queued.

The filters are kept in the address of the page, so a filtered view can be reloaded or sent to another administrator. On a phone, the filters other than the status chips are opened with the **Filters** button.

Every filter, every count and the paging are applied by the server, so the list stays fast with many jobs.

## The list

The jobs are listed in the order in which the workers take them: running jobs first, the longest-running at the top, then waiting jobs, the oldest first, and then failed and completed jobs, the newest first. 25, 50 or 100 jobs are shown on a page; the size chosen is kept in the browser.

In each row:

- The status, with a turning mark for a running job.
- The type of the job, with a **new upload** tag for the first processing of an uploaded file, and the job number.
- The owner. The list is filtered to the jobs of that account by a click on the name.
- The recording number, copied by a click. The title of the recording is never shown.
- The progress: the step of a running job (for example "Transcribing") with a bar when the service reports a share of the work, the place in line of a waiting job, or the attempt and the countdown of a job that waits for its next attempt.
- The time: the running time of a running job, the waiting time of a waiting job, the total time of an ended job.
- For a failed job, the kind of error and the first line of the message. A **Temporary** error was retried automatically until no attempt was left. A **Permanent** error, such as a refused API key or an unsupported file, was not retried.

The list is refreshed every 5 seconds while the tab is shown. Refreshing pauses while the browser tab is hidden or a confirmation is open, and it can be turned off with **Auto-refresh**. When a refresh fails, a banner is shown and the last list stays on the page; the next attempts are made at growing intervals, up to one minute.

The tab can be used with the keyboard: a row is reached with Tab, the next and the previous row with the arrow keys, the details are opened with Enter and closed with Escape, and a row is selected with Space.

## Job details

The details of a job are opened by a click on its row, on the right (at the bottom on a phone):

- The owner, with a link to the account in User management, and the recording number.
- The queue, the progress, the time and, for a running job, the time after which it counts as stuck.
- The attempts and their outcome, for example "Temporary error, failed after 3 attempts (automatic retries: 2)" or "Permanent error, not retried". The same count is used in the timeline and the list.
- The error message, at most 500 characters, with a button that copies it.
- The timeline: when the job was queued, the attempts that failed before, when the current attempt started, when the next attempt is due, when a cancel was asked for, and when the job ended.
- The other jobs of the same recording, each of which can be opened in turn.
- The actions that apply to the job.

## Actions

| Action | Applies to | What happens | Confirmation |
|---|---|---|---|
| Retry | Failed jobs | The job is queued again with its attempts reset. It is refused while another job of the same type waits or runs for the recording. | No |
| Retry now | Jobs that wait for their next attempt | The wait is skipped, so the job is taken by the next free worker. | No |
| Cancel | Waiting and running jobs, except live recording stitches and merges | A waiting job is removed and its recording is put back as it was. A running job is marked as canceling, and the work is stopped at the next safe point. | Yes |
| Delete | Failed and completed jobs | The job is removed from the list. For a failed new upload, the recording and its audio are deleted as well; this is stated in red in the confirmation. | Yes |
| Clear completed | The completed jobs of the filtered list | The jobs are removed from the list. The recordings are not changed. | Yes, with the number |
| Clear failed | The failed jobs of the filtered list | The jobs are removed from the list, and a job still held by the transcription service is released there. The recordings keep their failed status. | Yes, with the number |
| Retry temporary failures | The failed jobs of the filtered list with a temporary error | Each one is retried, as with **Retry**. | Yes, with the number |

With the clear and retry buttons above the list, every job the filters select is cleared or retried, not only the page shown.

Rows can also be selected with their check boxes. An action is then applied, from the bar that appears, to every selected job for which it is allowed, and the number of jobs is named in the confirmation. The result is reported in a message such as "Retried 5. Skipped 2: A job of this type is already running." A job that has changed state since the list was read is skipped with the reason.

The owner of a job is not emailed about an action of an administrator. The result is shown in the processing queue of the owner as usual.

The owner of a job and a full administrator follow the same rules. A full administrator who uses the processing queue of the main page on the job of another account gets the same result as on this tab.

## Privacy

On the tab, a job is named by its number, its recording by its number and its owner by username. The title and the file name of a recording, its transcript and summary, the options of a job (prompts, languages, hotwords), the task of a transcription service and the full error text are never sent to the browser. Before the error message is shortened to 500 characters, credentials, tokens and server paths are removed from it.

An administrator gains no access to a recording through this tab.

## How long jobs are kept

Completed jobs are kept for seven days after they end. Failed jobs are kept for `job_failed_retention_hours` hours, 168 (seven days) by default, so a failure of Monday can still be looked into on Wednesday. `0` keeps failed jobs until they are cleared. The setting is changed in **System settings** or with `JOB_FAILED_RETENTION_HOURS` in `.env`; the cleanup is run once a day.

## Audit log

Every action of an administrator on this tab is recorded in the [audit log](audit-log.md), with the administrator, the job number, the recording number, the owner and the outcome:

| Event | Recorded when |
|---|---|
| `admin.job.retried` | A job was retried or released for its next attempt (`action`: `retry` or `retry_now`) |
| `admin.job.canceled` | A job was canceled (`result`: `removed` or `cancel_requested`) |
| `admin.job.deleted` | A job was deleted (`recording_deleted` for a failed new upload) |
| `admin.jobs.cleared` | The completed or failed jobs of a selection were cleared or retried, with the number and the names of the filters |

A refused action is recorded with the outcome `failed` and the reason. Reading the list is not recorded, since no content of a recording is shown.

## API

These routes are used by the tab. They are open to a full administrator, signed in or with an API token without scopes; requests from a browser need the usual CSRF token.

| Route | Purpose |
|---|---|
| `GET /admin/jobs` | One page of jobs. Query: `status` (`running`, `waiting`, `retrying`, `failed`, `completed`), `queue` (`transcription`, `summary`, `index`, `convert`), `job_type`, `user_id`, `q`, `since` (`1h`, `24h`, `all`), `page`, `per_page` (at most 100). Unknown values are ignored. |
| `GET /admin/jobs/overview` | The queue cards and the totals. |
| `GET /admin/jobs/<id>` | One job with its timeline and the other jobs of its recording. |
| `POST /admin/jobs/<id>/retry` | Retry a failed job. |
| `POST /admin/jobs/<id>/retry-now` | Skip the wait of a job before its next attempt. |
| `POST /admin/jobs/<id>/cancel` | Cancel a waiting or running job. |
| `DELETE /admin/jobs/<id>` | Delete an ended job; a waiting or running job is canceled, as with `DELETE /api/recordings/jobs/<id>`. |
| `POST /admin/jobs/bulk` | `{"action": "retry" \| "retry_now" \| "cancel" \| "delete", "ids": [...]}`, at most 100 ids. The jobs done and the jobs skipped, with the reason, are listed in the answer. |
| `POST /admin/jobs/clear` | `{"status": "completed" \| "failed", "filters": {...}}` clears the jobs of the filters. With `"action": "retry"` and `"status": "failed"`, each one is retried instead, and with `"temporary_only": true` only the failures after a temporary error. |

Errors are answered with a `code` and a message in the language of the administrator, as on the other routes.
