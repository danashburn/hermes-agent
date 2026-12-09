# DAN-1744 v0.23.6 port — round 2

## Result

Fixed the anchor-less Google Chat turn ownership fault. Each gateway event now gets a private turn ID when processing starts; watch/process notification injection assigns it before admission. Google Chat carries that ID in its adapter metadata and uses it for the typing card, final-send patch, and completion cleanup. The adapter no longer chooses a slot from thread-wide current-turn state.

The scratch reproducer was copied into `tests/gateway/test_google_chat.py`. It failed before the production change because only one card was created, then passed after the change. The replay is parameterized for both completion orders: the watch turn ends first, and the person turn ends first. `tests/gateway/test_background_process_notifications.py` also checks that a synthetic event keeps its gateway-owned ID while its stale reply anchor remains cleared.

## Touched source and test files

- `gateway/platforms/event.py`: added a private, non-serialized field for gateway-owned typing-turn identity.
- `gateway/platforms/base.py`: assign an identity as processing begins; expose it to Google Chat's typing metadata without changing other adapters' outbound metadata.
- `gateway/platforms/helpers.py`: allow Google Chat's per-turn metadata hook to use an identity when a reply anchor is absent; other adapters retain their anchor behavior.
- `gateway/run.py`: carry the source identity into Google Chat turn metadata.
- `gateway/run_notifications.py`: assign an identity to injected process/watch events before admission, independently of the cleared reply anchor.
- `plugins/platforms/google_chat/adapter.py`: key typing cards by explicit turn identity, use that identity during completion cleanup, and remove thread-wide fallback state. SUCCESS still patches `·`; CANCELLED patches `interrupted`; real failure still uses the no-reply line and owner alert.
- `tests/gateway/test_google_chat.py`: add the two-order anchor-less overlap replay and give low-level lifecycle tests explicit IDs.
- `tests/gateway/test_background_process_notifications.py`: assert the watch injection keeps a turn identity and no stale reply anchor.

No cron, slash, late-notification admission, media-answer, or card-answer behavior was intentionally changed. The relevant existing tests passed in the runs below.

## Verification

Environment: `/home/dan/work/scratch/dan1744-0236/.venv/bin/python`, `TMPDIR=/home/dan/work/scratch/dan1744-0236/tmp`; repository runner `scripts/run_tests.sh`.

- Recorded importer scope (`/home/dan/work/scratch/read0236/importer-tests-broad.txt`): **17 files**, 542 passed, 6 failed, 31 skipped on this branch. Base `297b2d93`: 17 files, 520 passed, 6 failed, 31 skipped. The branch has **22 more passes**, with the same six failures and skips. The six failures are the existing attachment fallback assertions in `tests/gateway/test_native_warning_coverage.py`: they expect `/setup-files`, while the configured notice is a Google Drive-link message. They fail identically on base.
- Focused Google Chat adapter file: **92 passed**. It was included in the importer run.
- Focused background process notification file: **35 passed**. It was included in the importer run.
- Additional `tests/gateway/test_completion_delivery.py`: **42 passed**.
- Anchor-less replay and watch identity checks: **3 passed** in the focused selection; replay covers both turn completion orders.
- Previous broad run before identity propagation was scoped to Google Chat had unrelated metadata-validation failures. That implementation was corrected and the full recorded importer scope rerun; the final counts above are from the corrected, pushed head.

The requested **74-file** manifest is not present in the checkout or available scratch artifacts. The independent read's recorded importer manifest contains 17 paths; that exact list was rerun on both branch and base. `ticket.md`, `gateway-1829-sequence.log`, and the prior `out0236/REPORT.md` were also absent from the checkout, so this report uses the supplied brief and `/home/dan/work/scratch/read0236/READ.md` plus its reproducer.

## Source snapshots and hashes

- `out0236/adapter.py` is byte-identical to `plugins/platforms/google_chat/adapter.py`: SHA-256 `7c9facf51840bc825b7899daed52fb96203c95d300dc1419408dea69f912ffee`.
- `out0236/gateway-run_notifications.py` is byte-identical to `gateway/run_notifications.py`: SHA-256 `df5422d2171c9ec61f061b18cb53a8dc148a0780c866d7a1b8863e83326e1831`.
- `out0236/adapter.diff` and `out0236/gateway-run_notifications.diff` are diffs from base `297b2d93`.
- Branch head at report creation: `58a9f8a5`.

## Commits pushed

- `90bef894` — Fix anchorless Google Chat typing turn ownership
- `58a9f8a5` — Keep typing identities scoped to Google Chat turns
