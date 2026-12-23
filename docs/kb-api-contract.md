<!-- scope: HTTP conventions, error envelope, status codes, pagination AS USED IN THIS REPO -->

## Shape of the API
- Single prefix **`/api`** — no versioning. The frontend ships inside the same Tauri bundle as the backend, so there is never a compatibility window to bridge
- **`snake_case` JSON everywhere** (fields mirror the Python names); the TypeScript client (`frontend/src/services/api.ts`) declares the same shapes — no camelCase aliasing layer
- OpenAPI served at `/api/openapi.json`, interactive docs at `/api/docs`
- Localhost-only, single-user desktop backend — but **not unauthenticated**. Loopback binding is not a boundary: any local process can reach the port. Every HTTP and WebSocket request carries a per-launch capability secret (`X-MediaSorter-Capability`; WebSockets pass it in the subprotocol, having no headers), compared in constant time. A request with an `Origin` must also match the exact allowlist. The one exemption is a genuine CORS preflight — an `OPTIONS` carrying both an allowed `Origin` and an `Access-Control-Request-Method` — because a browser cannot attach the header to one; the request that follows it is authenticated normally. See `backend/app/core/api_security.py` and `SECURITY.md`
- Media reads require authentication and are restricted to configured library roots and the application's data directory; resolved paths outside those roots return 403.

## Error Envelope
Every error goes through the global `MediaSortException` handler:

```json
{ "error": "Task 'abc' not found", "code": "TASK_NOT_FOUND", "details": { "task_id": "abc" } }
```

| Status | Code | Raised by |
|---|---|---|
| 400 | `CONFIG_ERROR` | invalid non-source config for an operation |
| 404 | `TASK_NOT_FOUND` / `OPERATION_NOT_FOUND` / `FILE_NOT_FOUND` | unknown id/path |
| 409 | `CONFLICT` | second concurrent long operation; report requested before completion |
| 415 | `UNSUPPORTED_MEDIA` | thumbnail/diff on an unreadable or unsupported file (client falls back to a placeholder) |
| 422 | `CONFIG_VALIDATION_ERROR` / `SOURCE_UNAVAILABLE` / `PATH_OVERLAP` | invalid config body, unavailable source, or overlapping paths |
| 500 | `INTERNAL_ERROR` / `SORTING_ERROR` / … | unhandled or operation failure |
| 503 | `ENCODER_UNAVAILABLE` | AI endpoint with no local encoder (tier off / model missing) |
| 507 | `INSUFFICIENT_STORAGE` | destination volume can't hold the copy |

Never raise bare `HTTPException` — subclass `MediaSortException` so the envelope stays
uniform.

## Response Models
- Declare `response_model` on endpoints with stable shapes (`HealthResponse`, `HardwareResponse`, `AnalysisResponse`, `TaskProgressResponse`, …)
- **Documented dict exceptions**: the config blob (`GET/POST /config`), report payloads, and preview payloads are returned as `dict` on purpose — their shapes track the sort pipeline and a mirror model would silently drop new fields. Each such route carries a comment saying so
- `TaskProgressResponse` (`api/schemas.py`) is shared by analysis, scan, preview, and sort polling endpoints so they cannot drift

## Long-running Operations
1. `POST /{analysis|scan|preview}/start` or `/sorting/start` accepts a caller
   `idempotency_key` and promptly returns the task identity. Replaying the same
   kind/key returns that task; a different start while any operation is active
   returns 409 with the active task identity and kind.
2. Poll the matching task URL with optional `after_sequence`. The response
   includes operation kind, status, phase-local progress, ordered bounded events,
   partial issues, and a terminal result or structured failure.
3. POST the matching `/{task_id}/cancel` route. Cancellation is idempotent and
   cooperative: blocking traversal/signature work observes a thread-safe token;
   an in-flight verified file operation is allowed to finish consistently.
4. `GET /sorting/{task_id}/report` → 409 while not completed, 404 if completed without a result.

Video preview items can report `duplicate_evaluation: "unknown"` with
`duplicate_unknown_reason: "video_perceptual_not_computed"`. They have no reviewed
destination, so the frozen plan lists them in `unresolved_sources` and execution leaves
each one (with its companions) in place as `kept_in_place` with
`kept_reason: "duplicate_check_unresolved"`. They never block Execute and never fail
as unplanned actions; a later preview can sort them.

## Reviewed content tags

When AI tagging is enabled, preview items carry `ai_tags`: the tags the local model
proposes for `sort` and `duplicate` items, or `null` when tagging was off for the
file. The frozen plan stores them on each primary action. `POST /sorting/start`
accepts `reviewed_tags: [{ source, tags[] }]`, which replaces the proposal for each
listed file in that run only; tags are trimmed and case-insensitively de-duplicated,
at most 50 per file and 100 characters each. A file the plan has no tags for, a
file outside the plan or a repeated file returns 409
`details.reason: "invalid_reviewed_tags"` before anything runs. A run with a plan
writes exactly the reviewed tags and never runs the model; an empty list writes no
AI tags. Tags are written only to the file a run places; a copy set aside under
`_copies/` is never tagged, so a `duplicate` item's proposal applies only once Review
chooses it as the keeper, and Review offers no tag editor for a set-aside copy.
`PUT /sorting/plans/{plan_id}/review-state` persists the edits as
`tag_edits` so they survive a restart; states saved earlier read as `[]`.

## Reviewed placements

`POST /sorting/placements` accepts the same `plan_id`, `excluded_roots` and
`reviewed_sets` as `/sorting/impact`. Its typed response contains `placements`,
each with `source`, final `destination`, `disposition`, `keeper`, `companion_role`
and recorded `provenance`. These are actions from the exact derived frozen plan
used by execution, including companions and collision suffixes. The stored plan
and filesystem are unchanged. Missing plans and changed source/config scope
return the same 409 conflicts as impact. Execution still enforces its additional
source, destination, space and mutation-authorization gates.

`reviewed_sets` may name files for which the plan has no transfer (already in the
destination or a reference, kept in place, duplicate check unresolved). A set in which
nothing is transferred has no effect and never blocks a run. Otherwise a file without a
transfer keeps its source, and the decision is refused if it would need one for it. These
409 `details.reason` values apply to `/sorting/impact`, `/sorting/placements` and
`/sorting/start`, before anything is written:

| `details.reason` | Meaning |
|---|---|
| `unplanned_review_decision` | the preview never saw `source_path` |
| `unsupported_no_action_decision` | `source_path` has no transfer, but the decision needs one |
| `incomplete_review_decision` | the kept `source_path` is a copy of `missing_path`, which the decision does not set aside |
| `contradictory_review_decisions` | two sets give `source_path` different outcomes; send one agreed decision |
| `incompatible_companions` | the two sides carry different companion files |

The run follows the derived plan: a file Review set aside goes to `_copies/` even when it
only looks like the kept file.

The frontend query is keyed by plan, scope and decisions. It clears old reviewed
destinations while resolving a new choice, blocks execution on pending/error
resolution, and refreshes open comparisons without changing their pair order.
No-action/reference rows retain their source and never invent a placement.

## Recovering a reviewed plan

`GET /sorting/plans/{plan_id}/recovery` restores the scope the plan was previewed with:
it re-applies the skipped folders stored in the snapshot before comparing configuration,
destination and sources, and returns them as `excluded_root_ids` and `excluded_roots`.
Clients must send those ids as `excluded_roots` with every later impact, placements and
start request. A skipped folder that was removed or points elsewhere returns 409
`details.reason: "stale_plan_scope"`.

## Desktop shutdown

`POST /health/shutdown` has the normal capability and exact-origin protections.
Only a shell-owned uvicorn server installs a shutdown callback; a shared/external
server returns 409 instead of being stopped. An authorized request signals both
operation/model task managers before stopping the server and returns the typed
`HealthResponse` with `status: "stopping"`. Lifespan cleanup drains workers with a
bounded grace period before hard cancellation and service cleanup.

## Pagination
`GET /reports` uses bounded limit/offset — SQLite reads `LIMIT -1` as unbounded, so
bounds live at the query layer:

```python
limit: int = Query(default=20, ge=1, le=500)
offset: int = Query(default=0, ge=0)
```

Response: `{"operations": [...], "total": n, "limit": l, "offset": o}`.

## CORS & WebSocket Origins
- CORS (bootstrap.py): explicit `localhost`/`127.0.0.1` + the three Tauri origins (`tauri://localhost`, `https://tauri.localhost`, `http://tauri.localhost`) + a regex for any `localhost:<port>` Vite dev server
- Browsers do **not** apply CORS to WebSocket handshakes → `/api/logs` does its own anchored origin check (`^http://(localhost|127\.0\.0\.1)(:\d+)?$` — a bare `startswith` would accept `localhost.attacker.com`)

## File Downloads
Report export returns `StreamingResponse` with `Content-Disposition: attachment` and
exposes the header via `Access-Control-Expose-Headers` so the frontend can read the
filename.

## ⚠️ Never
- Never skip `response_model` on a stable-shape endpoint; never add an undocumented dict return
- Never mix naming styles — this API is `snake_case`, end to end
- Never return an unbounded list — bound pagination params at the query layer
- Never add credentials or media-provider secrets to the API; tagging and categorization
  are local-only and outbound access is limited to explicit update/model-download paths.
- Never use `Any` in Pydantic schema fields
- Never trust client-side validation alone — `POST /config` re-validates every key server-side
