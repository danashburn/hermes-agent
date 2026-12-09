VERDICT: FAIL

# DAN-1744 independent read — Hermes v0.23.6 port

## Hashes and source identity

- `out0236/adapter.py`: `34469e74397e2886394cdf5054629dd2392cc82cd94217d5d6b475f2472473a3` — matches the branch file `plugins/platforms/google_chat/adapter.py` byte for byte.
- `out0236/gateway-run_notifications.py`: `0f857cc6fb43bb785f47f04a79eb6ed564f5f1a3d17e20edfd3df1982376afbb` — matches the branch file `gateway/run_notifications.py` byte for byte.
- Base 297b2d93 hashes: adapter `01ec082c9bd67a97ce8da5fd41643b47ef1ac2056f0717250b09eda97de803ba`; gateway `4f125a7aa04efa4cdb366f47d9a1e93cfcc34e4554b466a569ae3fe7f75b5aa0`. Both match the supplied live-base hashes.
- Branch head read: `fdcc3fd3a71d1c9afa1a74eddaf897d2064b58d5`, branch `dan1744-v0236`.

## Findings

- `plugins/platforms/google_chat/adapter.py:1112-1117` and `:1415-1419`; `gateway/run_notifications.py:957-962`: **same-thread anchor-less turns borrow the previous turn's typing-card slot.** `_typing_slot` uses `_typing_turn_by_thread` whenever a turn has no ID. The watch injection path clears `source.message_id` and creates a synthetic event without a reply anchor, so `typing_metadata_for_turn` cannot add `_typing_turn_id`. Concrete case: Elijah's turn M1 has a thinking card; its watch notification starts another turn in the same thread before M1 finishes. The second `send_typing` resolves to M1's key and does not create its own card; its final send can patch M1's card, and its completion cleanup uses the `None` key. That violates the requirement that each overlapping turn own its card.

## Requested behavior review

- **Stranded-card result behavior: PASS.** SUCCESS patches a tracked card to `·`; CANCELLED uses the interrupted label; failure uses the sorry line and owner alert. The changed adapter tests cover SUCCESS and FAILURE. Existing cron-card and slash-command tests also pass.
- **Overlapping cards: FAIL.** Explicitly anchored same-thread turns and different-thread turns are isolated by the changed tests. The anchor-less watch turn in the supplied 18:29 sequence is not; see finding above and the scratch reproducer.
- **Late notification admission: PASS.** The adapter only drops internal `process_registry_synthetic` notifications when the same thread is marked answered; an unanswered thread and a non-internal human event are retained. The gateway admission hook sets an accepted receipt and returns before starting the second turn. The scratch point-3 test passed.
- **Person-facing send marking: PASS by inspection and changed tests.** Text, card, URL image, image-file and document paths use `_mark_answered_after_person_send`; unsuccessful sends, cron sends, interim sends and typing-card creation do not mark the thread answered.
- **Unrequested behavior changes:** none found in the diff beyond the requested success cleanup, per-turn card tracking and late process-notification suppression.

## Test commands and results

Environment for each command: `TMPDIR=/home/dan/work/scratch/read0236/tmp /home/dan/work/scratch/dan1744-0236/.venv/bin/python -m pytest -q`.

- Changed tree, first 16 importer files from the initial scan (listed without `test_completion_delivery.py` in the recorded command): **548 passed, 6 failed, 30 skipped** in 303.18s.
- Base 297b2d93, those same first 16 files in `/home/dan/work/scratch/read0236/base`: **528 passed, 6 failed, 30 skipped** in 292.64s.
- The six failures in both trees are the same existing attachment-fallback assertions in `tests/gateway/test_native_warning_coverage.py`, expecting `/setup-files` while the code posts the configured Google Drive-link notice. They are baseline failures, not introduced by this change.
- The additional importer `tests/gateway/test_completion_delivery.py` was found via `from gateway import run_notifications` and run separately. Changed tree: **42 passed** in 69.86s. Base: **42 passed** in 67.03s.
- My tests at `/home/dan/work/scratch/read0236/test_review_regressions.py`: **2 passed, 1 failed**. The failing test, `test_same_thread_watch_without_message_anchor_gets_its_own_card`, reproduces the overlap finding; the point-3 test passed.

The complete changed/base suite total across all 17 importer files is respectively 590 passed / 6 failed / 30 skipped and 570 passed / 6 failed / 30 skipped. The 20-pass delta is the added coverage in the changed branch.

## Scope and artifacts

No tracked source file under `~/work/tickets/DAN-1744` was modified; its working tree is clean. Scratch artifacts are `READ.md`, `test_review_regressions.py`, `importer-tests.txt`, `importer-tests-broad.txt`, the base checkout, and pytest temp files under this directory.
