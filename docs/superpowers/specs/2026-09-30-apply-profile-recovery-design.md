# Apply Profile and Failed-Task Recovery Design

## Goal

Make the Windows GUI action **\u5957\u7528\u6b64\u65b9\u6848\u5230\u9009\u4e2d\u4efb\u52a1** save the live GUI settings, refresh every selected task snapshot, and resume selected failed tasks without discarding reusable work.

## Behaviour

1. The GUI action saves all currently visible settings to the selected profile before applying it. The task snapshot is therefore derived from current GUI values, including API base URLs, models, and account-selection fields.
2. For pending or queued tasks, applying the profile only replaces `settings_snapshot.json`; it does not remove task files.
3. For failed tasks, the action replaces the snapshot and submits `start_worker(..., resume=True)`. The normal capacity check decides whether the worker starts immediately or becomes queued. Existing checkpoints and generated assets remain untouched.
4. If a failed task cannot be submitted because it has no input or `start_worker` raises, it remains `failed`; status gains `retry_required: true` and `retry_required_reason`, and its log receives `\u9700\u8981\u91cd\u8bd5\uff1a<reason>`.
5. A successful worker submission (immediate or queued) clears `retry_required` and `retry_required_reason`. The task-list display maps a failed task marked `retry_required` to `\u9700\u8981\u91cd\u8bd5`.

## Boundaries

- The operation never stops a running task and never overwrites its snapshot.
- No cache cleanup happens as part of profile application, including text, TTS, images, cover, and video assets.
- The existing image model-list probe remains informational: success for `/models` is not represented as image-generation permission verification.

## Design

`pipeline_runner.apply_profile_to_jobs` will accept already-materialized settings (or expose a dedicated apply-and-resume helper) so the GUI can persist its form first and pass those live settings. The pipeline helper owns status and log mutations as well as worker dispatch, which makes recovery testable without Tk.

The GUI handler remains a thin coordinator: collect selection, call `_apply_config_form(save_profile=True)`, invoke the pipeline operation, refresh the list, and show a result summary. The existing label formatter reads the retry marker before the ordinary `failed` label.

## Tests

Focused pipeline tests cover snapshot replacement with live settings, no artifact removal for queued jobs, successful resume submission including capacity queueing, and failed submission retry markers/logs. A GUI-independent display test covers the `\u9700\u8981\u91cd\u8bd5` label. Existing compilation and full test suites provide regression coverage.
