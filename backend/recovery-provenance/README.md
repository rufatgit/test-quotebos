# Quotivus Recovery Image — Provenance Controls

> Existing contents describe the December 18, 2026 build. Its OCI archives,
> `source-manifest.json`, and `artifacts/build-record-202612181705.json` are
> historical records and must remain unchanged.

This directory contains the source manifest, build script, and artifacts for the
Quotivus authentication recovery image.

---

## Files

| File | Purpose |
|---|---|
| `source-manifest.json` | SHA-256 fingerprint of every build input file |
| `build-recovery.ps1` | Reproducible build script (PowerShell 5.1+) |
| `artifacts/` | OCI tar archives and build records (created by the build script) |

## CI and trusted build evidence

The repository CI workflow runs tests and static checks with read-only source
access. A passing CI run is test evidence; it does not attest to an image's
build inputs or sign an artifact. This checkout has no published or signed
build attestation. Its local Statements are self-asserted and are not
independently generated or verified by a trusted build platform.

The tag-gated release workflow is implemented at
`.github/workflows/release-images.yml`. It separates builds, GHCR publication,
attestation creation, and verification. Its existence does not mean it has
run: no hosted release or GitHub-generated attestation exists until a
repository administrator configures the required controls, a release run
succeeds, and the resulting image digests and attestations are independently
verified. See [`GITHUB_RELEASE.md`](GITHUB_RELEASE.md) for the controls and
verification procedure.

Keep evidence types distinct. CI results are test evidence only. Statements
and migration records generated locally are unsigned and self-asserted. GitHub
SBOMs are generated SPDX package inventories; artifact attestations are signed
claims about specified image subjects and workflow identity. Only successfully
verified hosted artifacts qualify as trusted release evidence. No claim of
trusted provenance is made for this checkout.

The currently checked local ARM64 migration image was built from the reduced
Docker context with tag `quotivus-migrator:local-20261220T1457Z` and digest
`sha256:ac6dce120cb223bdbe503cc7036cf38be379754f25686efed9b0afb7b6776110`.
Its self-asserted build record is
`artifacts/migration-build-record-20261220T1457Z.json`. This local image and
record are not signed, registry-backed, or trusted production release
evidence.

See [`GITHUB_RELEASE.md`](GITHUB_RELEASE.md) for the tag-gated GHCR release
workflow, repository configuration prerequisites, and local structural checks.

---

## Base image

```
python:3.14.4-slim
Manifest-list digest (all platforms):
  sha256:2ca02f32b4d9d893863367ce07ec1972819f476dd38d8612f2a9cb6a41cbb727

linux/amd64 image digest:
  sha256:2409290aa375de35f6492db84c700067d5c4c2aacfaf770c155d7528fb68bcf1

linux/arm64/v8 image digest:
  sha256:1966fc5ef37f7b8b4907cc8ce0898cf9fa6f64dc0205295da532374e877c3597

Verified via:
  docker buildx imagetools inspect python:3.14.4-slim
```

The build script passes the manifest-list digest to `--build-arg PYTHON_BASE_IMAGE`
so BuildKit resolves the correct per-platform image automatically.

---

## OCI labels applied to every build

| Label | Value |
|---|---|
| `org.opencontainers.image.title` | Quotivus Authentication Recovery API |
| `org.opencontainers.image.source` | `https://github.com/quotivus/quotivus@<commit>` |
| `org.opencontainers.image.revision` | `worktree-snapshot-<short-commit>-plus-<N>untracked` |
| `org.opencontainers.image.created` | ISO-8601 UTC build timestamp |
| `org.opencontainers.image.base.name` | `python:3.14.4-slim` |
| `org.opencontainers.image.base.digest` | manifest-list digest above |
| `io.quotivus.artifact` | `authentication-recovery` |
| `io.quotivus.lockfile.sha256` | SHA-256 of `requirements-recovery.lock` |
| `io.quotivus.source.manifest.sha256` | SHA-256 of `source-manifest.json` |

### Why the revision is not the bare commit hash

Five of the 18 build-input files (`Dockerfile.recovery`,
`Dockerfile.recovery.dockerignore`, `requirements-recovery.in`,
`requirements-recovery.lock`, `recovery.py`) are untracked in Git.
The image cannot be reproduced from the commit alone.
The revision label therefore describes the actual source state honestly:
`worktree-snapshot-<commit>-plus-5untracked`.

---

## Reproducibility

### What is deterministic

- All 28 application dependencies are pinned to exact versions with 511
  per-package SHA-256 hashes in `requirements-recovery.lock`.
- The base image is pinned by manifest-list digest in the build command.
- `--require-hashes` is enforced in the Dockerfile `pip install` step.
- The build script verifies every input file hash before starting.

### What is not bit-for-bit reproducible

- **Layer timestamps.** BuildKit records `created` timestamps in each layer.
  Two builds of identical inputs at different times produce different digests.
- **Compiler non-determinism.** Some C extensions (argon2-cffi-bindings,
  cffi, psycopg-binary) ship pre-built manylinux wheels, so their content is
  stable. Pure-Python packages are bit-for-bit identical.
- **Untracked source files.** Until the five untracked files are committed, any
  local modification to them silently changes the build without a Git record.
  The build script detects this via hash verification.

---

## Running the build

```powershell
# The unqualified source-manifest.json belongs to the historical December
# build. New release candidates use a separately generated timestamped
# source-manifest-release-<UTC timestamp>.json.

# From the repository root, using an already prepared release snapshot:
powershell.exe -NoProfile -ExecutionPolicy Bypass -File backend/recovery-provenance/build-recovery.ps1 `
  -ManifestPath backend/recovery-provenance/source-manifest-release-<UTC timestamp>.json

# Verify the selected manifest inputs and base digest only:
powershell.exe -NoProfile -ExecutionPolicy Bypass -File backend/recovery-provenance/build-recovery.ps1 `
  -ManifestPath backend/recovery-provenance/source-manifest-release-<UTC timestamp>.json -VerifyOnly

# Full build (both platforms, OCI archives with BuildKit SBOM/provenance):
powershell.exe -NoProfile -ExecutionPolicy Bypass -File backend/recovery-provenance/build-recovery.ps1 `
  -ManifestPath backend/recovery-provenance/source-manifest-release-<UTC timestamp>.json
```

The December `source-manifest.json`, archives, build record, and Statement are
historical and must not be changed. A release manifest records the actual Git
commit, complete status snapshot, exact hashes and Git status of the 18 image
inputs, and the pinned base image. A dirty working tree stays identified as
dirty; unrelated files are excluded by the recovery Docker ignore file, not
represented as a clean checkout.

The final recovery image runs as UID/GID `10001:10001`. Application files are
root-owned and read-only; the recovery Compose overlay uses a read-only root
filesystem, drops Linux capabilities, disables privilege escalation, limits
processes, and provides only a temporary `/tmp` tmpfs for writable runtime
space.

Output is written to `backend/recovery-provenance/artifacts/`:

```
artifacts/
  quotivus-recovery-amd64-<timestamp>.tar   OCI archive, linux/amd64
  quotivus-recovery-arm64-<timestamp>.tar   OCI archive, linux/arm64
  build-record-<timestamp>.json             Digest record for both artifacts
```

---

## Verifying attestations in an OCI archive

```powershell
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [System.IO.Compression.ZipFile]::OpenRead("artifacts/quotivus-recovery-amd64-<ts>.tar")
$entry = $zip.Entries | Where-Object { $_.FullName -eq "index.json" }
$reader = [System.IO.StreamReader]::new($entry.Open())
$index = $reader.ReadToEnd() | ConvertFrom-Json
$reader.Close()
$zip.Dispose()

# Should show 2+ manifests: image + attestation(s)
$index.manifests | Select-Object mediaType, @{N='platform';E={$_.platform}}, @{N='type';E={$_.annotations.'vnd.docker.reference.type'}}
```

---

## Remaining gaps (pending commit of recovery files)

Until `Dockerfile.recovery`, `Dockerfile.recovery.dockerignore`,
`requirements-recovery.in`, `requirements-recovery.lock`, and
`recovery.py` are committed to Git:

1. `git clone` + `git checkout <commit>` cannot reproduce the build.
2. The revision label cannot honestly use a bare commit hash.
3. Any local edit to the untracked files bypasses Git history silently.

The hash-verification step in `build-recovery.ps1` is the current mitigation.
Committing all recovery files to this branch is the definitive fix.

---

## Custom local-build provenance for future builds

The standalone `local_build_provenance.py` tool produces and validates a
supplementary in-toto Statement v1 for a future local build. It does not
rewrite the build script, an existing record, an OCI archive, or historical
attestations. It refuses to generate output unless source input hashes,
source-manifest digest, and archive hashes match the supplied build record.

The proposed identifiers are:

| Purpose | Identifier |
|---|---|
| Predicate type | `https://quotivus.com/attestations/local-build-provenance/v1` |
| Build type | `https://quotivus.com/buildtypes/docker-desktop-buildkit/v1` |
| JSON Schema | `local-build-provenance.schema.json` |

These are proposed identifiers. The schema and build-type documentation in
this repository have **not** been published at those URLs. Quotivus must
publish stable schemas under its controlled domain before external consumers
rely on these identifiers.

### Statement and predicate fields

The standard envelope contains `_type` (`https://in-toto.io/Statement/v1`),
`subject` (each OCI archive name plus its actual SHA-256 digest),
`predicateType`, and `predicate`. Custom build claims stay inside `predicate`.
Each OCI archive is a subject; its image manifest digest is also reported as a
predicate artifact detail. The subject digest binds the statement to the exact
archive bytes. It does not substitute for registry-side verification.

The versioned predicate schema defines:

* `buildType` and `invocation`: local operator invocation, timestamps and
  command description.
* `environment`: Docker Desktop with BuildKit as the local execution
  environment; available Docker and Buildx versions when captured. Unavailable
  version details are null, not guessed.
* `source`: Git commit, snapshot description, source-manifest SHA-256 and each
  manifest input path and digest.
* `dependencies`: lockfile digest, base-image reference, manifest-list digest
  and per-platform base-image digests.
* `artifacts`: platform, archive name and digest, and image manifest digest.
* `assertions`: self-asserted status, which values were recorded, which
  digests this local tool rechecked, and explicit trusted-platform and SLSA
  status fields.

Local verification means this utility recomputed file digests and compared
them with the supplied manifest/record. Commit identity and invocation details
are recorded claims. None of these checks means an independent trusted build
platform generated or verified the provenance. Docker Desktop/BuildKit is
described as the local execution environment, not claimed as a trusted
platform identity. The statement has no `runDetails.builder.id` and makes no
SLSA Build L1, L2, or L3 conformance claim.

### Future generation and validation

After a future build has produced its new timestamped build record and OCI
archives, run from the repository root in PowerShell or another shell with
Python 3.9+ with `jsonschema` installed from `backend/requirements-dev.txt`:

```text
python backend/recovery-provenance/local_build_provenance.py generate --record backend/recovery-provenance/artifacts/build-record-<new-timestamp>.json --manifest backend/recovery-provenance/source-manifest.json --output-dir backend/recovery-provenance/artifacts --command "pwsh backend/recovery-provenance/build-recovery.ps1"
python backend/recovery-provenance/local_build_provenance.py validate backend/recovery-provenance/artifacts/local-build-provenance-<UTC-timestamp>.json
```

The generator verifies the manifest inputs and output archives against the
record before writing a new UTC-timestamped Statement. It refuses to overwrite
an existing Statement. It records available Docker and Buildx versions;
Docker Desktop and BuildKit version fields remain null unless captured by a
future enhancement. These environment fields remain self-reported. Do not use
this tool against the frozen December record as a way to generate historical
provenance.

The validator checks the in-toto Statement envelope contract and the custom
predicate with a Draft 2020-12 JSON Schema validator. RFC 3339 date-time and
URI formats are asserted.

### Prerequisites, guarantees, and trust limits

Python 3.9 or later and the development dependencies in
`backend/requirements-dev.txt` are required; this includes the maintained
`jsonschema` Draft 2020-12 implementation used by the generator. Generation
accepts a source manifest only from within the current repository, a build
record and output directory only from within `artifacts/`, and declared source
inputs only when their canonical relative paths are in the fixed expected
input set. Absolute paths, traversal, missing or extra inputs, duplicate input
paths, and symlinks resolving outside the permitted root are rejected.

The generator cross-checks actual Git HEAD against the manifest and record,
captures current Git working-tree status separately, recomputes source,
archive, and OCI blob digests, and checks OCI index, descriptor, image-manifest,
config, platform, and attestation relationships against the build record.
JSON parsing rejects duplicate object keys. Output is written to a temporary
file, flushed, and atomically linked to a new exclusive destination; an
existing timestamped output is never overwritten.

These are local integrity checks over supplied files. They do not authenticate
the operator, establish that a claimed snapshot was the exact build context,
verify a registry or base image against an external trust root, or make local
provenance independently trusted. Statements are not signed, and are not
independently generated or verified by a trusted build platform. Do not claim
SLSA Build L1, L2, or L3 conformance.

Run the local tests with the verified command:

```text
python backend/recovery-provenance/test_local_build_provenance.py -v
```
