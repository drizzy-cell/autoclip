# Mobile Safari media transport design

Status: implementation plan for the Studio mobile web client. This document does not change runtime behavior.

## Goals
- Upload large iPhone videos without restarting from byte zero after a transient connection loss.
- Keep upload state on the server, bound temporary storage, and reject conflicting or oversized chunks.
- Allow Safari's native media element to play protected source and rendered video without exposing the long-lived AutoClip API token.
- Preserve the existing durable import queue and current desktop behavior.
- Keep all media on the configured AutoClip server storage; no third-party upload service is introduced.

## Resumable upload protocol
Use the existing durable queue item as the parent resource. Add a separate upload-session record keyed by an opaque random session ID and bound to exactly one queue item and its batch.
1. Client creates or resumes a session with expected file size, extension, and idempotency key.
2. Server returns session ID, fixed chunk size, accepted byte ranges, expiry, and status. Validate queue state and disk space before allocating.
3. Client sends chunks with Content-Range and per-chunk SHA-256. Chunks use exclusive server-owned temporary files; identical retries are idempotent, conflicting duplicates return 409.
4. Record accepted chunks atomically in the existing queue ledger or a versioned companion table. Never trust client-reported offsets alone.
5. Finalize verifies contiguous coverage, total size, whole-file SHA-256, extension, and batch ownership. Then commit through the existing commit_source path exactly once.
6. Clean up expired sessions conservatively; never remove committed sources or active sessions. Keep one-shot upload as compatibility fallback.
Required safeguards: per-chunk and total-size limits, disk reserve checks, item/batch ownership, path containment, atomic transitions, bounded concurrency, and tests for disconnect, retry, race, disk-full, and corruption.

## Safari playback and download authorization
Do not add the long-lived API token to media URLs or make user media public.
Introduce a short-lived, single-purpose media grant. Mint it only after an authenticated API request verifies access to the exact project/media resource. Scope it to read-only GET/HEAD, use high entropy and short expiry, and support revocation. Store server-side or sign with rotation and strict audience/path binding.
Pass the grant in a narrowly scoped media URL because native video and download navigation cannot attach custom headers. Redact grants from logs, analytics, referrers, and error telemetry; set restrictive cache and referrer headers.
Support byte-range requests under the same grant so seeking works. HEAD must not consume a one-time grant because Safari may probe before GET.
Do not use a general query-token bypass. Do not broaden the existing template-preview exception to user media.

## Client behavior
- Persist upload session ID, item ID, file size, last modified time, and file fingerprint in IndexedDB; never persist the API token there.
- On reconnect, query server status and reconcile accepted ranges before sending more chunks.
- Show byte-based progress and retry/resume state. Verify the file fingerprint if the user reselects a file.
- Use playsInline, native controls, and byte-range playback. Add safe-area and dynamic viewport CSS separately.
- For iOS export, use an authorized download URL and provide a Save to Files fallback. Do not claim direct Photos saving until a separate share/export flow is tested.

## Rollout and validation
- Add protocol and authorization tests before enabling the client.
- Keep the one-shot upload endpoint until the resumable path is proven.
- Test iOS Safari interrupted uploads, backgrounding, range seeks, expired/revoked grants, and large MOV files.
- Test desktop regression and all existing quality-gate groups.
- No deployment, hosted storage, paid API, or merge to main is part of this change.

## Implementation progress

The first backend resumable-upload slice is now present on the feature branch:

- `backend/services/studio/resumable_import_uploads.py` stores per-item upload sessions and fixed-size chunks beneath the managed queue item directory.
- Session creation binds the upload to the existing queue item and batch, checks the declared extension/size, and preserves the 2 GiB disk reserve.
- Chunk writes validate Content-Range and SHA-256, use atomic file replacement, and make an identical retry idempotent while rejecting a conflicting duplicate range.
- Finalization requires every chunk, rechecks each stored chunk's size and digest, assembles and hashes the complete file, then hands it to the existing `commit_source` path exactly once.
- Routes are exposed under `/import-queue/items/{item_id}/uploads`; the existing multipart source endpoint remains available as fallback.
- Regression tests cover successful assembly, duplicate retries, and conflicting duplicate chunks.

The client retry path now keeps the completed upload receipt until an optional subtitle upload also succeeds. If subtitle transfer fails, selecting the same source again reuses the completed session, safely repeats finalization, and retries the subtitle rather than attempting to create a new upload against an already-committed queue item. Local-storage writes and cleanup are best-effort: Safari storage restrictions no longer abort an otherwise valid active upload, although a transfer without a persisted hint cannot resume after the tab is closed. Progress is calculated from accepted bytes, including chunks reconciled from the server.\n\nThe Studio batch-import frontend is now wired to use the resumable endpoints. It stores only a file identity hint and upload-session ID in browser local storage (never the API token), reuses the session when the same file is reselected, asks the server for accepted chunk ranges, skips already received chunks, hashes each new chunk in the browser, and updates the existing upload-progress UI. The server derives batch ownership from the queue item rather than trusting a client-supplied batch ID. Finalization retains a small completion receipt so a lost response can be retried safely. This is not yet a fully background-resumable Safari upload: the user must keep the tab active during the current transfer, and after a browser restart must reselect the same file so Safari can provide a new File handle. Automated tests have been added but have not been run in this environment; GitHub Actions currently reports no workflow runs for the latest commits. Secure native media playback/download grants and iOS export handling remain outstanding.
