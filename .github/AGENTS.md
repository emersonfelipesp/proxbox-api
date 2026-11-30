# .github/ Directory Guide

## Workspace Context

This file lives at `<repository-root>/.github/CLAUDE.md` inside the `personal-context` workspace.
Workspace guidance: `/root/personal-context/CLAUDE.md`.
Per-repo deep-dive: `/root/personal-context/claude-reference/proxbox-api.md`.
Submodule layout and cross-repo links: `/root/personal-context/claude-reference/dependency-map.md`.

---

## Purpose

Public GitHub Actions CI, documentation, package publication, and container
publication workflows for `proxbox-api`, plus the explicitly authorized Gitea
package and deployment controls. The checked deployment contract may include
source/package binding, signed receipt verification, and fail-closed cleanup;
documentation must still omit credentials, concrete control-plane addresses,
secret values, and private runner inventories.

## Workflow Index

| File | Trigger | What it does |
|------|---------|--------------|
| `.gitea/workflows/artifact-v3-compatibility.yml` | Gitea: pull request / manual dispatch | Runs a bounded, disposable upload/download checksum probe for the Gitea-compatible artifact v3 actions on `ci-untrusted-python312`. |
| `.gitea/workflows/publish-gitea.yml` | Gitea: authorized manual dispatch from `main` | Publishes an exact tagged package and repository-linked immutable manifest without deploying it. |
| `.gitea/workflows/deploy-production.yml` | Gitea: `develop` push / authorized manual dispatch from `main` | Deploys reviewed `develop` to staging; production requires exact package/source/artifact binding, green CI with no unsigned bypass, a single-use authorization, signed completion evidence, and unconditional proof cleanup. |
| `ci.yml` | Push to `main` or a `v*` tag; PR to `main`, `develop`, or `testing`; Release published; manual dispatch | Lint (ruff), compile, import smoke checks, run the non-E2E core suite with the enforced 65.40% branch-inclusive coverage ratchet and retained XML report, build the real prepared release sdist and its extracted Docker context with `--network=none`, then run the E2E Docker matrix (dev or pypi mode). Docker-backed E2E runs with the `mock_http` marker; the in-process MockBackend pass runs separately. |
| `docs.yml` | Push to `main` | Builds MkDocs site and deploys to GitHub Pages |
| `docker-hub-publish.yml` | Called by `publish-testpypi.yml` on Release, or manual dispatch | Builds and pushes Alpine-based Docker images to Docker Hub: raw (uvicorn), nginx (nginx+mkcert+uvicorn), granian (granian+mkcert), plus experimental PyO3/Rust variants |
| `publish-testpypi.yml` | RC tag push or RC-only manual dispatch; GitHub Release published | Builds the exact tagged source on GitHub, validates its wheel and sdist on Python 3.12/3.13, and publishes the same artifacts. Candidate validation uses two xdist workers with loadgroup isolation; Python 3.13 keeps branch coverage, uploads XML evidence for 14 days, and retains duration telemetry while omitting the terminal missing-lines report. `rcN` versions publish to TestPyPI; final/post releases publish to PyPI, then publish Docker images and run post-publish E2E. |
| `publish-proxmox-mock.yml` | GitHub Release published | Builds the standalone mock package once, publishes the same artifacts to TestPyPI, validates the uploaded wheel with a detached copy of the standalone behavioral tests in an isolated environment, and publishes the original artifacts to PyPI. Existing-version collisions fail instead of accepting unknown index content. It never builds or publishes an image. |
| `publish-proxmox-mock-image.yml` | Manual dispatch with exact version | Requires the protected `standalone-mock-production` environment and a fully populated immutable release manifest, then builds qualified Debian/glibc images for `linux/amd64` and `linux/arm64` and assembles the versioned index from the current run's captured image digests. |
| `rust-reconcile.yml` | Push / PR to `main`, `testing`, or `v*`; manual dispatch | Runs Rust unit tests for `proxbox-reconcile-rs`, installs the local native extension, runs strict Rust/Python reconciliation parity tests, and builds wheel artifacts across the supported POSIX Linux/macOS runtimes for Python 3.12 and 3.13. Windows is not a supported service runtime because safety-critical state uses POSIX advisory locks. |
| `nightly-schema-refresh.yml` | Scheduled (nightly) | Runs `scripts/refresh_schemas.py` and opens a PR if schemas changed |
| `release-docker-verify.yml` | Called after successful Docker publication / manual dispatch | Pulls and smoke-tests every published standard and experimental Docker tag only after the release publication workflow succeeds. |

## CI Scheduling

Ordinary branch pushes start the full `ci.yml` graph only for `main`. Mirrored
`develop` and `testing` pushes do not start it. Pull requests targeting `main`,
`develop`, or `testing` retain the complete checks and compatibility matrix.

Opened, synchronized and reopened pull requests run the complete CI and Rust
graphs even when they are drafts. Do not repeat these graphs when an unchanged
draft becomes ready. Keep the complete required summaries and every producer.

Workflow concurrency groups pull-request runs by workflow name and PR number.
A newer run can cancel an obsolete run for that PR, including its image
preparation and E2E jobs. Different PRs remain independent. All other events
use a unique run-id group and disable cancellation, so main, tag, release, and
manual certification runs do not replace or cancel one another. Keep these
non-PR groups unique: `cancel-in-progress: false` alone does not prevent the
platform from replacing an older pending run in a shared group.

Version-tag, published-release, and manual triggers remain enabled. They can
still certify the same commit independently. Successful-run reuse requires a
separate design that binds the workflow, selected mode, and dependency inputs;
the source commit alone does not identify floating development dependencies.
Do not reduce the supported matrix or change the publication workflows to
implement this scheduling policy.

## CI Job Dependencies

```
ci.yml (push/PR — dev mode E2E only)
├── test
├── test-py311-floor
├── test-free-threaded (required focused regression)
├── docker-bind-smoke  (raw + granian bind-host startup checks)
├── setup             (generates E2E matrix)
├── build-netbox-image (pulls or source-builds each NetBox version once, then uploads a short-lived image artifact)
├── prepare-e2e-service-images (PostgreSQL + Redis + nginx via mirror.gcr.io/library)
├── prepare-proxmox-image (builds local proxmox-mock/ image from Dockerfile.dev per pve/pbs/pdm service marker)
├── build-proxbox-image (builds each proxbox-api Docker target once per dependency mode)
└── e2e-docker        (loads prepared image artifacts; needs: test + setup + image-prep jobs; transport × NetBox version matrix)
    - dev mode:  netbox-proxbox from the `develop` branch tarball (always-latest plugin; avoids stale-pin drift and chicken-and-egg with unreleased plugin tags)
                 proxbox-api artifact built from local checkout with DEV_OVERRIDES (netbox-sdk + proxmox-sdk from GitHub)
    - pypi mode: netbox-proxbox from PyPI; proxbox-api artifact built from local checkout without overrides
    - NetBox image handling: `build-netbox-image` pulls the public image when available and falls back to a source build when the registry image is missing. E2E jobs always download/load the prepared artifact instead of pulling the registry image again.
    - Docker Hub quota control: official Python/PostgreSQL/Redis/nginx/Ubuntu bases use `mirror.gcr.io/library`; Proxmox mock images are built from the local `proxmox-mock/` package with `Dockerfile.dev` instead of pulling `emersonfelipesp/proxmox-sdk`.
    - NetBox readiness waits up to 20 minutes for migrations/search indexing, then checks `/api/status/` before creating tokens.
    - Every PVE matrix leg registers the HTTP Proxmox mock through a CA-backed internal TLS adapter in both the standalone backend and netbox-proxbox. It discovers the live cluster name and qualifies dry-run, first, and idempotent repeat `GET /sync/individual/cluster` calls over the backend HTTP boundary. PBS and PDM do not expose the PVE cluster-status contract and skip this qualification.
    - Docker-backed Proxmox E2E uses pytest marker `mock_http`; the separate in-process MockBackend pass uses `mock_backend`.

`test-free-threaded` is a required focused compatibility regression. It creates an isolated
Python 3.14t environment without installing root project metadata, installs the
focused dependencies needed to import and run the probe, compiles the package,
and runs `scripts.verify_free_threaded_auth_heartbeat`. Do not expand it
to the full pytest suite until the SQLAlchemy C-extension event-registry teardown
no longer segfaults during `engine.dispose()` on free-threaded Python. The job is
a forward-compatibility probe; supported production and complete-test runtimes
remain Python 3.12 and 3.13.

rust-reconcile.yml
├── test         (cargo test --no-default-features, local native install, strict parity)
└── build-wheels (needs: test; maturin wheel artifacts for supported Linux/macOS runtimes)

ci.yml (release event — both dev + pypi modes)
└── e2e-docker matrix runs both netbox_proxbox_mode=dev and netbox_proxbox_mode=pypi

publish-testpypi.yml (staged package release)
├── prepare-release         (validate tag/version; build exact tagged wheel + sdist)
├── validate-built-artifacts (install exact wheel + sdist on py3.12/3.13)
├── TestPyPI lane
│   ├── publish-testpypi   (needs: prepare-release + validate-built-artifacts)
│   └── validate-testpypi  (needs: prepare-release + publish-testpypi; installs package from TestPyPI across py3.12/3.13, then runs local checks)
└── PyPI lane
    ├── validate-pypi-candidate (needs: prepare-release + validate-built-artifacts; local checks across py3.12/3.13)
    ├── e2e-pre-publish         (needs: prepare-release + validate-built-artifacts; dev deps — proxbox-api local build + DEV_OVERRIDES; same 20-minute NetBox readiness gate)
    ├── publish-pypi            (needs: prepare-release + validate-pypi-candidate + e2e-pre-publish)
    ├── validate-pypi           (needs: prepare-release + publish-pypi; installs package from PyPI)
    ├── publish-docker          (needs: prepare-release + validate-pypi; calls docker-hub-publish.yml mode=publish, which verifies the published images before returning)
    └── e2e-post-publish        (needs: publish-docker + prepare-release; published Docker Hub image + PyPI netbox-proxbox; same 20-minute NetBox readiness gate)

## E2E Dependency Modes

| Mode | netbox-proxbox (in NetBox container) | proxbox-api container | netbox-sdk / proxmox-sdk (in proxbox-api) |
|------|--------------------------------------|-----------------------|-------------------------------------------|
| **dev** | `develop` branch tarball (always-latest; see `ci.yml` → "Resolve netbox-proxbox install target") | Built from local checkout with `--build-arg DEV_OVERRIDES=...` | `git+https://github.com/emersonfelipesp/netbox-sdk.git@main` and `git+https://github.com/emersonfelipesp/proxmox-sdk.git@main` |
| **published** | PyPI `netbox-proxbox` | Docker Hub `emersonfelipesp/proxbox-api:<version>` | PyPI versions from `uv.lock` (no override) |

`DEV_OVERRIDES` is injected via `ARG DEV_OVERRIDES` in the Dockerfile builder stage. Normal production builds leave `DEV_OVERRIDES` empty (default `""`), so there is no impact on published images.

## Docker Image Tags

| Image | `latest` tag | Version tag |
|-------|-------------|-------------|
| Raw (uvicorn, HTTP) | `latest` | `<version>` |
| Nginx (nginx+mkcert, HTTPS) | `latest-nginx` | `<version>-nginx` |
| Granian (granian+mkcert, HTTPS) | `latest-granian` | `<version>-granian` |
| Raw PyO3/Rust experimental | `experimental`, `pyo3-rust` | `<version>-pyo3-rust` |
| Nginx PyO3/Rust experimental | `experimental-nginx`, `pyo3-rust-nginx` | `<version>-pyo3-rust-nginx` |
| Granian PyO3/Rust experimental | `experimental-granian`, `pyo3-rust-granian` | `<version>-pyo3-rust-granian` |

All tags also have `sha-<commit>` variants (e.g., `sha-abc1234`, `sha-abc1234-nginx`, `sha-abc1234-granian`, `sha-abc1234-pyo3-rust`).

## Key Rules

- The `uv.lock` at the repo root must stay in sync with `pyproject.toml` because CI runs `uv sync --frozen`.
- Release workflows validate that the `pyproject.toml` version matches the Git tag before publishing.
- Package uploads intentionally do not use `twine --skip-existing`; if an artifact version was consumed, bump to the next `.postN` or `rcN` and publish that immutable version.
- Package-index credentials are step-scoped `TWINE_USERNAME` / `TWINE_PASSWORD`
  environment variables, never Twine command-line arguments.
- Do not add secrets to workflow files — use repository secrets (`PYPI_TOKEN`, `DOCKERHUB_TOKEN`, etc.).
- Keep `docs/development/ci-e2e-workflows.md` and
  `docs/pt-BR/development/ci-e2e-workflows.md` aligned with CI workflow changes.
- Keep `rust-reconcile.yml` aligned with `proxbox-reconcile-rs/Cargo.toml`,
  `proxbox-reconcile-rs/pyproject.toml`, and `tests/reconciliation/`.

## Complete required quality and documentation publication

The stable `CI complete` check requires all ten original CI jobs and every
matrix row to succeed, including the required free-threaded regression.
Failed, cancelled, skipped or missing results refuse admission.
`Rust reconciliation complete` requires every
supported test and wheel matrix row.

`Documentation complete` runs for every pull request to main. Its selector
uses verified Git commits and the original five documentation paths. Only
a verified unselected change may skip the build; failed or missing selection
fails the summary. Selected documentation still runs every original command.

Main documentation publication excludes changes consisting only of workflow
files, root and workflow agent guides, and the two CI workflow guides.
The exact router smoke test and its scoped agent guides are also CI-only:
`tests/test_router_smoke.py`, `tests/AGENTS.md`, and `tests/CLAUDE.md`.
Do not broaden this exception to other tests or documentation.
Normal documentation and mixed changes keep their original gh-pages publication. Manual validation
still builds documentation without publishing. This guard does not change
any package, image, release or application deployment workflow.
