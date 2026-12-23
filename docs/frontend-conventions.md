# Frontend conventions

Read for frontend changes; [design-system.md](design-system.md) owns UI geometry
and tokens. [development.md](development.md) owns setup and quality commands.

- TanStack Query owns server state. Hooks in `frontend/src/hooks/` own fetching
  and polling; `frontend/src/services/api.ts` owns API types, re-exported from
  `frontend/src/types/api.ts`.
- Surface errors through `errorUtils.ts`, toasts and per-step retry props. Never
  display raw stack traces. Keep root/app ErrorBoundary and startup splash coverage.

Status polling (`usePollBackoff`) never gives up on a task because the backend could
not be asked: no response, a timeout or a server error keeps the task, slows the poll
to at most ten seconds and shows "Progress cannot be read right now". Only an answer
such as 404 or a terminal task state ends it. A finished run's report is a query of its
own with bounded retries. Queries and mutations use `networkMode: "always"`, because
the backend is local and must stay reachable when the machine is offline.

A settings change stays in `ConfigSaveQueue` until the backend confirms it or a later
change replaces it; screens show the changed value meanwhile. A scan or preview first
awaits `settleConfig()` and does not start while a change is unsaved or the saved
settings could not be validated. Number fields use `NumberInput`, which saves on Enter
or when the field is left, never per keystroke. Tag fields also add on blur.

Startup includes settings, completed-plan recovery, initial task diagnostics and
the first status snapshot of a reattached task. Keep the startup screen until
these settle and their navigation is applied. Initialize StageShell from the
allowed recovered stage; native `frontend_ready` must follow this startup gate.
Readiness latches so later polling cannot restart the loading screen.
`useInitialProgressRestoration` owns task reattachment and this one-time gate;
MainPage composes it after recovered-plan navigation.

A saved plan is forgotten only when the backend refuses it by name
(`lib/planRecovery.ts` lists the reasons), when its evidence does not match, or when
the user starts something that replaces it. A timeout, a server error or an unknown
refusal keeps the pointer and offers a retry in the banner area. A recovered plan
brings its run scope back (`preview_result.excluded_root_ids`) in the same update,
because impact, placements and start must all repeat the scope it was built with.

The interface locale belongs to `I18nProvider` and device storage. The title-bar
selector must not save `Config.language`, discard workflow artifacts, restart task
polling or change query identities. Backend `language` remains operational because
it affects generated category labels. Keep reviewed destinations stable while
translating their surrounding UI; exercise a running scan and a recovered plan in
the browser when changing locale wiring.

- Use semantic HSL tokens from `frontend/src/index.css` rather than raw colors.
- `SelectedSetActions` shares selection actions across Browse and duplicate review;
  pass the live selected sets and atomic `clearDecisions` callback, never an all-reset
  callback. Keep folder previews consistent with the backend's root-level special branches.
- Declare helpers before hooks/initializers: no-use-before-define is enforced.
- Run lint with zero warnings, format check, Vitest and build. Pure logic uses
  the node test environment; components opt into jsdom with its environment docblock.
- Axe's contrast and label-in-name rules run in Playwright because they need
  rendered pixels and canvas-based icon-font detection. Keep the semantic rules
  in Vitest; browser negative controls prove the rendering checks detect defects.
