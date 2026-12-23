"""Static checks for the supported GitHub Actions baseline."""

import itertools
import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def test_desktop_build_receives_app_notarization_credentials() -> None:
    workflow = yaml.safe_load((WORKFLOWS / "release.yml").read_text(encoding="utf-8"))
    steps = {step.get("name"): step for step in workflow["jobs"]["package"]["steps"]}
    for key in ("APPLE_SIGNING_IDENTITY", "APPLE_ID", "APPLE_PASSWORD", "APPLE_TEAM_ID"):
        assert steps["Build desktop app"]["env"][key] == f"${{{{ secrets.{key} }}}}"
        assert steps["Sign and verify outer packages"]["env"][key] == f"${{{{ secrets.{key} }}}}"


@pytest.mark.skipif(os.name != "posix", reason="Executes the POSIX Makefile recipe")
@pytest.mark.parametrize("populated", [False, True])
def test_tauri_build_clears_empty_credentials_without_erasing_real_ones(populated: bool) -> None:
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    cleanup = "\n".join(
        line.strip().removesuffix("\\").replace("$$", "$")
        for line in text.splitlines()
        if 'if [ -z "$$APPLE_' in line
    )
    keys = ("APPLE_SIGNING_IDENTITY", "APPLE_ID", "APPLE_PASSWORD", "APPLE_TEAM_ID")
    checks = "\n".join(
        f'test "${{{key}}}" = "fixture-value"' if populated else f'test "${{{key}+present}}" = ""'
        for key in keys
    )
    subprocess.run(
        [shutil.which("sh") or "sh", "-ec", cleanup + "\n" + checks],
        env={**os.environ, **dict.fromkeys(keys, "fixture-value" if populated else "")},
        check=True,
    )


def _matrix_rows(matrix: object) -> list[dict[str, object]]:
    """Every combination a matrix expands to, `include` rows taken verbatim."""
    if not isinstance(matrix, dict):
        return [{}]
    included = matrix.get("include")
    if isinstance(included, list):
        return [row for row in included if isinstance(row, dict)]
    axes = {
        str(key): value
        for key, value in matrix.items()
        if key not in {"include", "exclude"} and isinstance(value, list)
    }
    if not axes:
        return [{}]
    return [dict(zip(axes, values, strict=True)) for values in itertools.product(*axes.values())]


def _emitted_contexts(document: object) -> set[str]:
    """The exact check names this workflow reports, matrices expanded."""
    contexts: set[str] = set()
    assert isinstance(document, dict)
    jobs = document.get("jobs")
    assert isinstance(jobs, dict)
    for job_id, raw_job in jobs.items():
        assert isinstance(raw_job, dict)
        template = str(raw_job.get("name") or job_id)
        strategy = raw_job.get("strategy")
        matrix = strategy.get("matrix") if isinstance(strategy, dict) else None
        for row in _matrix_rows(matrix):
            context = template
            for key, value in row.items():
                context = context.replace(f"${{{{ matrix.{key} }}}}", str(value))
            assert "${{ matrix." not in context, f"unresolved context template: {context}"
            contexts.add(context)
    return contexts


def _assert_workflow_policy(source: str, policy: dict[str, object]) -> None:
    required = policy["required_contexts"]
    assert isinstance(required, list)
    assert _emitted_contexts(yaml.safe_load(source)) == {str(name) for name in required}
    native = source.split("  native:", maxsplit=1)[1].split("\n  docs-links:", maxsplit=1)[0]
    command = str(policy["native_clippy_command"])
    assert native.count(command) == 1


def _workflow_text() -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in sorted(WORKFLOWS.glob("*.yml")))


_USES = re.compile(r"""uses:\s*["']?([\w.-]+/[\w./-]+)@([^\s"']+)["']?(?:[ \t]+#[ \t]*(\S+))?""")
_COMMIT_SHA = re.compile(r"[0-9a-f]{40}")


def _action_generations(text: str) -> dict[str, set[str]]:
    """Each action's referenced generation, read through `@<sha> # vN` digest pins.

    Renovate pins actions to a commit and keeps the tag as a trailing comment.
    YAML parsing drops that comment, so this reads the raw text. A digest
    without its tag comment reports the digest itself, which no approved
    generation set contains.
    """
    generations: dict[str, set[str]] = {}
    for action, ref, comment in _USES.findall(text):
        tag = comment if _COMMIT_SHA.fullmatch(ref) and comment else ref
        generations.setdefault(action, set()).add(tag)
    return generations


def _action_name(uses: object) -> str:
    return str(uses or "").split("@", maxsplit=1)[0]


def test_official_actions_use_node_24_compatible_generations() -> None:
    workflows = _workflow_text()

    approved = {
        "actions/cache": {"v6"},
        "actions/checkout": {"v5", "v7"},
        "actions/setup-python": {"v7"},
        "actions/upload-artifact": {"v7"},
        "actions/setup-node": {"v7"},
        "actions/download-artifact": {"v8"},
    }
    generations = _action_generations(workflows)
    for action, versions in approved.items():
        observed = generations.get(action, set())
        assert observed, action
        assert observed <= versions, action


def test_all_explicit_node_toolchains_use_node_24() -> None:
    """Every `setup-node` step pins Node 24 — asserted per step, not by counting.

    This used to assert a literal step count, which made adding any job that
    needs Node fail a test about Node *versions*. The count was a proxy for the
    real rule and a worse one: it says nothing about a step that pins the wrong
    version, and it has to be edited every time the workflows grow.
    """
    pinned: list[tuple[str, str, str | None]] = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        for job_name, job in (document.get("jobs") or {}).items():
            for step in job.get("steps") or []:
                uses = str(step.get("uses") or "")
                if not uses.startswith("actions/setup-node"):
                    continue
                version = (step.get("with") or {}).get("node-version")
                pinned.append((path.name, job_name, None if version is None else str(version)))

    assert pinned, "no setup-node step found; this test would pass vacuously"
    wrong = [entry for entry in pinned if entry[2] != "24"]
    assert wrong == [], f"setup-node steps not pinned to Node 24: {wrong}"

    workflows = _workflow_text()
    assert "Set up Node 20" not in workflows
    assert 'node-version: "20"' not in workflows


def test_manual_release_validation_cannot_publish_without_a_tag() -> None:
    release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")

    assert "workflow_dispatch:" in release
    assert "if: startsWith(github.ref, 'refs/tags/v')" in release


def test_msi_smoke_resolves_the_installer_created_shortcut_target() -> None:
    release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    smoke = release.split(
        "      - name: Install, launch, and uninstall MSI on a clean Windows runner",
        maxsplit=1,
    )[1].split(
        "      - name: Install, launch, and uninstall NSIS on a clean Windows runner",
        maxsplit=1,
    )[0]

    assert "[Environment+SpecialFolder]::CommonPrograms" in smoke
    assert 'Get-ChildItem $programs -Filter "MediaSorter.lnk" -Recurse -File' in smoke
    assert "CreateShortcut($shortcut.FullName).TargetPath" in smoke
    assert '[IO.Path]::GetExtension($shell) -ine ".exe"' in smoke
    assert "Test-Path -LiteralPath $shell -PathType Leaf" in smoke
    assert "if (Test-Path -LiteralPath $shell)" in smoke
    assert "GetFileName($shell)" not in smoke
    assert "Windows\\CurrentVersion\\Uninstall\\*" not in smoke
    assert "$env:ProgramFiles\\MediaSorter\\MediaSorter.exe" not in smoke


def test_nsis_smoke_resolves_the_installer_created_shortcut_target() -> None:
    release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    smoke = release.split(
        "      - name: Install, launch, and uninstall NSIS on a clean Windows runner",
        maxsplit=1,
    )[1].split("\n      - name: Upload artifacts", maxsplit=1)[0]

    assert "[Environment+SpecialFolder]::Programs" in smoke
    assert "[Environment+SpecialFolder]::CommonPrograms" in smoke
    assert 'Get-ChildItem $programs -Filter "MediaSorter.lnk" -Recurse -File' in smoke
    assert "CreateShortcut($shortcut.FullName).TargetPath" in smoke
    assert '[IO.Path]::GetExtension($shell) -ine ".exe"' in smoke
    assert "Test-Path -LiteralPath $shell -PathType Leaf" in smoke
    assert "if (Test-Path -LiteralPath $shell)" in smoke
    assert "GetFileName($shell)" not in smoke
    assert "$env:ProgramFiles\\MediaSorter\\MediaSorter.exe" not in smoke
    assert "$env:LOCALAPPDATA\\MediaSorter\\MediaSorter.exe" not in smoke


def test_green_tag_pipeline_publishes_through_the_release_environment() -> None:
    release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    publish = release.split("  publish:", maxsplit=1)[1]

    assert "environment: github-release" in publish
    assert "draft: false" in publish
    assert "publish_release" not in release
    assert "smoke_evidence" not in release


def test_windows_install_proof_rejects_shared_roots_and_checks_child_failures() -> None:
    release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    assert "$rejected.ExitCode -ne 2" in release
    assert release.count("Split-Path (Split-Path $shell) -Leaf") == 2
    assert 'throw "Installed MSI startup failed"' in release
    assert 'throw "Installed NSIS startup failed"' in release
    assert 'throw "Reinstalled NSIS startup failed"' in release


def test_native_source_is_gated_on_every_shipped_platform() -> None:
    """Windows-only Rust code used to reach a release without tests or lint."""
    commands = ("cargo fmt --check", "cargo check", "cargo test", "cargo clippy")
    for workflow_name, job_name in (("ci.yml", "native"), ("release.yml", "check-native")):
        workflow = yaml.safe_load((WORKFLOWS / workflow_name).read_text(encoding="utf-8"))
        job = workflow["jobs"][job_name]
        rows = job["strategy"]["matrix"]["include"]

        assert job["runs-on"] == "${{ matrix.os }}"
        assert {row["os"] for row in rows} == {"macos-26", "windows-2025"}
        assert "if" not in job and "continue-on-error" not in job
        for step in job["steps"]:
            assert "if" not in step and "continue-on-error" not in step
            # Without bash, PowerShell ignores a failure before the last command.
            if len(str(step.get("run", "")).strip().splitlines()) > 1:
                assert step["shell"] == "bash"
        script = "\n".join(str(step.get("run", "")) for step in job["steps"])
        assert all(command in script for command in commands)


def test_release_native_gate_runs_on_a_shipped_platform() -> None:
    release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")

    native_gate = release.split("  check-native:", maxsplit=1)[1].split("\n  package:", maxsplit=1)[
        0
    ]
    assert "os: macos-26" in native_gate
    assert "cargo check --locked" in native_gate
    assert "cargo test --locked" in native_gate
    assert "cargo clippy --locked -- -D warnings" in native_gate
    assert "components: rustfmt, clippy" in native_gate
    assert "needs: [check-ci, check-native]" in release


def test_release_jobs_are_time_bounded_and_tag_builds_are_never_cancelled() -> None:
    workflow = yaml.safe_load((WORKFLOWS / "release.yml").read_text(encoding="utf-8"))

    for name, job in workflow["jobs"].items():
        assert isinstance(job.get("timeout-minutes"), int), name
    cancel = workflow["concurrency"]["cancel-in-progress"]
    assert cancel == "${{ !startsWith(github.ref, 'refs/tags/') }}"


def test_every_ci_and_release_job_is_time_bounded() -> None:
    for name in ("ci.yml", "release.yml", "version-release.yml"):
        workflow = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
        for job_name, job in workflow["jobs"].items():
            assert isinstance(job.get("timeout-minutes"), int), f"{name}: {job_name}"


def test_release_artifact_upload_retries_once() -> None:
    workflow = yaml.safe_load((WORKFLOWS / "release.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["package"]["steps"]
    uploads = [
        step for step in steps if str(step.get("uses", "")).startswith("actions/upload-artifact")
    ]

    first, retry = uploads
    assert first["continue-on-error"] is True and first["id"] == "upload"
    assert retry["if"] == "steps.upload.outcome == 'failure'"
    assert "continue-on-error" not in retry
    assert retry["with"]["overwrite"] is True
    assert {**first["with"], "overwrite": True} == retry["with"]


def test_version_release_previews_then_requires_a_green_candidate_and_the_release_app() -> None:
    text = (WORKFLOWS / "version-release.yml").read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    job = workflow["jobs"]["release"]
    steps = {step.get("name", step.get("uses")): step for step in job["steps"]}
    order = [step.get("name", step.get("uses")) for step in job["steps"]]

    assert workflow[True]["workflow_dispatch"]["inputs"]["dry_run"]["default"] is False
    assert steps["Require main"]["if"] == "github.ref != 'refs/heads/main'"
    configured = steps["Require the release App configuration"]
    early = steps["Require a working release App"]
    assert configured["if"] == early["if"] == "${{ !inputs.dry_run }}"
    assert "RELEASE_APP_CLIENT_ID" in configured["env"]["CLIENT_ID"]
    preview = steps["Preview the next version"]["run"]
    assert "release-it --ci --release-version" in preview
    assert "GITHUB_STEP_SUMMARY" in preview
    candidate = steps["Require a green Release candidate for this commit"]
    assert '--commit "$GITHUB_SHA"' in candidate["run"]
    assert "gh workflow run release.yml --ref main" in candidate["run"]
    assert candidate["run"].count("gh run rerun") == 1  # one retry, then stop
    assert 'if [ "$retried" = true ]' in candidate["run"]
    assert "cancelled)" in candidate["run"]  # a superseded candidate is followed
    mint = steps["Mint the release push token"]
    tag = steps["Tag the release"]
    for guarded in (candidate, mint, tag):
        assert guarded["if"] == "${{ !inputs.dry_run && steps.preview.outputs.version != '' }}"
    # The org App replaces any personal token; both mints use the same App.
    # Only the push mint may write; the fail-fast check gets a read-only token.
    for app_token, contents in ((early, "read"), (mint, "write")):
        assert _action_name(app_token["uses"]) == "actions/create-github-app-token"
        assert app_token["with"] == {
            "client-id": "${{ vars.RELEASE_APP_CLIENT_ID }}",
            "private-key": "${{ secrets.RELEASE_APP_PRIVATE_KEY }}",
            "permission-contents": contents,
        }
    assert _action_generations(text)["actions/create-github-app-token"] == {"v3"}
    assert "SEMANTIC_RELEASE_TOKEN" not in text
    assert tag["env"]["RELEASE_TOKEN"] == "${{ steps.release-app.outputs.token }}"
    assert "npm run release" in tag["run"]
    # No push credential persists from checkout through installs and the wait.
    (checkout,) = (
        step for step in job["steps"] if _action_name(step.get("uses")) == "actions/checkout"
    )
    assert checkout["with"]["persist-credentials"] is False
    assert (
        order.index("Require the release App configuration")
        < order.index("Require a working release App")
        < order.index("Preview the next version")
        < order.index("Require a green Release candidate for this commit")
        < order.index("Mint the release push token")  # the token lives one hour
        < order.index("Tag the release")
    )
    assert workflow["permissions"] == {"contents": "read", "actions": "write"}
    assert isinstance(job.get("timeout-minutes"), int)
    # No fallback to GITHUB_TOKEN for pushing: it could tag without triggering a build.
    assert "|| secrets.GITHUB_TOKEN" not in text
    installs = [step["run"] for step in job["steps"] if "npm ci" in str(step.get("run", ""))]
    assert installs == ["npm ci --ignore-scripts"]


def test_release_ref_is_verified_before_any_packaging_job_can_run() -> None:
    release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    source_gate = release.split("  check-ci:", maxsplit=1)[1].split(
        "\n  check-native:", maxsplit=1
    )[0]

    assert "fetch-depth: 0" in source_gate
    assert "node --test scripts/releaseability.test.cjs" in source_gate
    assert "node scripts/releaseability.cjs --verify-tag" in source_gate
    assert "npm ci --ignore-scripts" in source_gate
    assert source_gate.index("npm ci --ignore-scripts") < source_gate.index(
        "node scripts/releaseability.cjs --verify-tag"
    )
    assert "needs: [check-ci, check-native]" in release


def test_packaging_invokes_a_locked_all_extra_install_target() -> None:
    release_path = WORKFLOWS / "release.yml"
    release = yaml.safe_load(release_path.read_text(encoding="utf-8"))
    package = release["jobs"]["package"]
    package_runs = "\n".join(str(step.get("run", "")) for step in package["steps"])
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    install_release = makefile.split("install-release:", maxsplit=1)[1].split("\n\n", maxsplit=1)[0]

    assert "astral-sh/setup-uv@" in str(package["steps"])
    assert "make install-release" in package_runs
    commands = [
        shlex.split(command.strip().lstrip("@"), comments=True)
        for line in install_release.replace("\\\n", " ").splitlines()[1:]
        for command in line.split("&&")
    ]
    exports = [tokens for tokens in commands if tokens[:2] == ["uv", "export"]]
    assert len(exports) == 1
    assert {"--locked", "--all-extras", "--no-emit-project"} <= set(exports[0])
    assert any(tokens[:3] == ["uv", "pip", "install"] for tokens in commands)
    assert ["npm", "ci"] in commands
    assert "install: install-release" in makefile

    source_gate = (
        release_path.read_text(encoding="utf-8")
        .split("  check-ci:", maxsplit=1)[1]
        .split("\n  check-native:", maxsplit=1)[0]
    )
    assert "uv export --locked --all-extras" in source_gate
    ci = yaml.safe_load((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))
    pr_package = ci["jobs"]["packaging-smoke"]
    (install,) = (
        step["run"]
        for step in pr_package["steps"]
        if step.get("name") == "Install the locked dependencies"
    )
    assert "uv export --locked --all-extras" in install
    assert "--verify-frozen-runtime" in makefile


def test_shipped_local_ai_keeps_a_macos_intel_onnxruntime_wheel() -> None:
    pyproject = (ROOT / "backend" / "pyproject.toml").read_text(encoding="utf-8")
    lock = (ROOT / "backend" / "uv.lock").read_text(encoding="utf-8")

    # ONNX Runtime 1.24+ no longer publishes macOS x86_64 wheels. The release
    # matrix still includes the Intel runner, so the package's Python 3.11
    # profile must stay on the reviewed 1.23.2 wheel until upstream restores it.
    assert "onnxruntime>=1.23.2,<1.24; python_version < '3.14'" in pyproject
    assert 'version = "1.23.2"' in lock
    assert "onnxruntime-1.23.2-cp311-cp311-macosx_13_0_x86_64.whl" in lock


def test_native_ci_denies_clippy_warnings() -> None:
    workflow = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    native = workflow.split("  native:", maxsplit=1)[1].split("\n  docs-links:", maxsplit=1)[0]

    assert native.count("cargo clippy --locked -- -D warnings") == 1
    assert "components: rustfmt, clippy" in native
    assert "Canonical command: maintenance/workflows.py" in native


def test_ci_emits_every_exact_generated_policy_context() -> None:
    workflow = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    policy = json.loads((ROOT / "contracts" / "workflow-policy.json").read_text(encoding="utf-8"))

    _assert_workflow_policy(workflow, policy)


def test_workflow_policy_guard_detects_context_and_clippy_mutations() -> None:
    workflow = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    policy = json.loads((ROOT / "contracts" / "workflow-policy.json").read_text(encoding="utf-8"))
    mutations = (
        workflow.replace("name: build", "name: build-renamed", 1),
        workflow.replace(str(policy["native_clippy_command"]), "cargo clippy --locked", 1),
    )

    for mutated in mutations:
        try:
            _assert_workflow_policy(mutated, policy)
        except AssertionError:
            continue
        raise AssertionError("workflow policy mutation was not detected")


def test_active_media_tagging_documentation_is_uniformly_local_only() -> None:
    required_claims = {
        ROOT / "README.md": "no cloud media provider or credential path",
        ROOT / "SECURITY.md": "stores no cloud media credentials",
        ROOT / "docs" / "design.md": "there is no cloud tagger",
        ROOT / "docs" / "settings-reference.md": "local-only",
        ROOT / "docs" / "kb-api-contract.md": "Never add credentials or media-provider secrets",
        ROOT / "docs" / "kb-backend.md": "Never add cloud media providers or credential fields",
        ROOT / "docs" / "kb-testing.md": "there is no cloud media tagger",
    }

    missing = {
        str(path.relative_to(ROOT)): claim
        for path, claim in required_claims.items()
        if claim not in path.read_text(encoding="utf-8")
    }
    assert missing == {}


def test_release_retries_transient_tauri_bundler_download_failures() -> None:
    release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    build_step = release.split("      - name: Build desktop app", maxsplit=1)[1].split(
        "      - name: Reject post-sign payload mutation", maxsplit=1
    )[0]

    assert "for attempt in 1 2 3" in build_step
    assert "if make build-tauri; then" in build_step
    assert 'if [ "$attempt" -eq 3 ]; then' in build_step
    assert "Tauri bundling retry" in build_step


def test_frozen_backend_bundles_runtime_resources() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    tauri = json.loads(
        (ROOT / "frontend" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
    )

    assert "--collect-all=app.resources" in makefile
    assert "bundle-clip" not in makefile
    assert "bundle-clip" not in release
    # A recursive resources glob is correct here, and the previous assertion that it must be
    # absent is what broke four releases.
    #
    # It was split into `resources/backend/**` + `resources/ffmpeg/**` to keep
    # on-demand AI model packs out of the installer. But packs never live here:
    # ModelInstaller roots them at `resolve_app_paths().data_dir / "ai-models"`,
    # a PlatformDirs location written at runtime, so no glob over the source tree
    # can pick them up.
    #
    # The split cost two things. `resources/ffmpeg/**` matched nothing, because
    # fetch_ffmpeg writes three flat files and `**` needs a directory to descend
    # into. And splitting changed the bundled layout, so the backend landed
    # somewhere other than Contents/Resources/resources/backend/ and packaging
    # verification failed on a missing artifact.
    assert tauri["bundle"]["resources"] == ["resources/**/*"]


def test_model_packs_are_never_bundled_into_the_installer() -> None:
    """The reason a recursive resources glob is safe, asserted rather than assumed.

    Packs are rooted at the PlatformDirs data directory and written at runtime,
    so no glob over the source tree can sweep them into the bundle. If that ever
    changes, the recursive resources glob stops being safe and this fails first.
    """
    installer = (ROOT / "backend" / "app" / "services" / "ai" / "model_installation.py").read_text(
        encoding="utf-8"
    )

    assert 'MODEL_ROOT_NAME = "ai-models"' in installer
    assert "resolve_app_paths().data_dir / MODEL_ROOT_NAME" in installer
    assert "src-tauri" not in installer


def test_every_bundled_resource_glob_matches_something() -> None:
    """A declared glob that matches nothing aborts the Tauri build.

    `resources/ffmpeg/**` matched nothing and stranded four tags with no
    installers: `fetch_ffmpeg` writes three flat files and no directory, so a
    trailing `**` had nothing to descend into. `resources/backend/**` was fine
    only because that tree happens to contain a subdirectory.

    Tauri v2 requires the trailing `*` in `resources/**/*` to include files at
    every depth, so the glob has to be right rather than merely broad.
    """
    config = json.loads(
        (ROOT / "frontend" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
    )
    tauri_root = ROOT / "frontend" / "src-tauri"

    for pattern in config["bundle"]["resources"]:
        static_prefix = pattern.split("*", maxsplit=1)[0].rstrip("/")
        target = tauri_root / static_prefix
        if not target.is_dir():
            continue  # not built in this checkout; the release job builds it
        assert any(path.is_file() for path in tauri_root.glob(pattern)), (
            f"{pattern} matches no files"
        )


def test_the_windows_job_runs_the_whole_backend_suite() -> None:
    """P2-TEST-002 and WIN-NEW-8. Windows-only contracts are `skipif` elsewhere,
    so the Windows job is the only place they run; an allowlist of modules
    let new contracts and the rest of the suite skip on NTFS unnoticed. The
    job therefore selects no files: every module runs, and capability-gated
    tests skip only with a named reason."""
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8"))
    windows = workflow["jobs"]["backend-windows"]
    runs = [str(step["run"]) for step in windows["steps"] if "pytest" in str(step.get("run", ""))]

    assert "windows" in str(windows["runs-on"])
    assert windows["name"] == "Backend — Windows path / DirectML contracts"
    assert len(runs) == 1
    assert "tests/" not in runs[0]
    assert " -k " not in runs[0]


def test_the_transfer_and_catalog_suites_also_run_on_apfs() -> None:
    """The same argument in the other direction: APFS is case-insensitive and
    stores names decomposed, so proving the transfer and identity rules only on
    the Linux runner proves them for a filesystem no user has."""
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8"))
    macos = workflow["jobs"]["backend-macos"]
    invocation = " ".join(str(step.get("run", "")) for step in macos["steps"] if "run" in step)

    assert "macos" in str(macos["runs-on"])
    for module in (
        "tests/test_verified_transfer.py",
        "tests/test_transfer_end_to_end.py",
        "tests/test_catalog.py",
        "tests/test_path_identity.py",
    ):
        assert module in invocation, module


def test_the_release_attests_provenance_with_minimal_permissions() -> None:
    """P2-SEC-002 / DEC-02. Attestations are an integrity anchor for an app that
    stays unsigned. The grant that mints them is OIDC, so it belongs to exactly
    one job and no other."""
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8"))
    publish = workflow["jobs"]["publish"]

    assert publish["permissions"] == {
        "contents": "write",
        "id-token": "write",
        "attestations": "write",
    }
    attests = [
        step for step in publish["steps"] if "attest-build-provenance" in str(step.get("uses", ""))
    ]
    assert len(attests) == 1
    subjects = str(attests[0]["with"]["subject-path"])
    for extension in (".dmg", ".msi", ".exe", ".zip"):
        assert extension in subjects, extension

    # The mint must not be handed to any other job in the file.
    for name, job in workflow["jobs"].items():
        if name == "publish":
            continue
        assert "id-token" not in (job.get("permissions") or {}), name


def test_the_docs_refuse_to_call_attestations_signing() -> None:
    """DEC-02's third acceptance. An unnotarized DMG is *blocked* by default on
    current macOS; a release note implying provenance fixes that would be
    telling users something false about their own machine."""
    signing = (ROOT / "docs" / "release-signing.md").read_text(encoding="utf-8").lower()

    assert "attestation" in signing
    assert "not code signing" in signing or "are not signing" in signing
    assert "gh attestation verify" in signing
    assert "notariz" in signing


# Two installs deliberately resolve outside the backend lock, and both are the
# point of the job they sit in. Naming them exactly — rather than pattern-
# matching them away — means a *new* unlocked install still fails the check.
DELIBERATELY_UNLOCKED_INSTALLS = frozenset(
    {
        # `archive-security` proves `scripts/fetch_ffmpeg.py` survives malicious
        # archives with nothing but pytest present. Installing the backend's
        # dependencies here would destroy the very condition it tests.
        "python -m pip install pytest",
        # The frontend `build` job validates generated JSON against a schema. It
        # never imports the backend, so the backend lock does not describe it.
        "pip install jsonschema --quiet --disable-pip-version-check",
    }
)


def test_every_python_install_resolves_through_the_lock() -> None:
    """No workflow may resolve Python dependencies fresh.

    `pip install -e ".[dev]"` ignored `backend/uv.lock` and re-resolved on every
    run, so a dependency release could turn `main` red without a commit. That is
    not hypothetical: `pillow-heif` 1.6.0 began shipping `py.typed` with no
    `__all__` on 2026-08-31 and broke `mypy --strict` on `main` and both open
    pull requests at once, six days before anyone looked.

    The rule is that the versions CI tests are the versions the lock names, so
    the only permitted installer is an export of that lock. `--no-deps` on the
    project itself is what keeps it honest: the dependency set comes from the
    export or from nowhere.
    """
    offenders: list[str] = []
    for workflow in sorted(WORKFLOWS.glob("*.yml")):
        document = yaml.safe_load(workflow.read_text(encoding="utf-8"))
        assert isinstance(document, dict)
        jobs = document.get("jobs")
        assert isinstance(jobs, dict)
        for job_id, job in jobs.items():
            assert isinstance(job, dict)
            for step in job.get("steps") or []:
                if not isinstance(step, dict):
                    continue
                run = str(step.get("run") or "")
                for line in run.splitlines():
                    stripped = line.strip()
                    if "pip install" not in stripped:
                        continue
                    # An export of the lock, or the project with its
                    # dependencies deliberately withheld, are the two allowed
                    # shapes. `--upgrade pip` bootstraps pip itself.
                    if (
                        "-r requirements.ci.txt" in stripped
                        or "-r backend/requirements.ci.txt" in stripped
                        or "--no-deps" in stripped
                        or "--upgrade pip" in stripped
                    ):
                        continue
                    if stripped in DELIBERATELY_UNLOCKED_INSTALLS:
                        continue
                    offenders.append(f"{workflow.name}:{job_id}: {stripped}")

    assert not offenders, "unlocked Python installs:\n" + "\n".join(offenders)
