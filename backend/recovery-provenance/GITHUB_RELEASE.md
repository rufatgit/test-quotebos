# GitHub Actions container release workflow

## Scope and trust boundary

`.github/workflows/release-images.yml` runs only for `vMAJOR.MINOR.PATCH` tag
pushes. Its first job fails unless repository variable
`QUOTIVUS_RELEASE_ENABLED` is exactly `true`. The workflow builds three image
archives without registry write access, publishes them in a separate job,
generates and attaches GitHub provenance and per-platform SBOM attestations,
then verifies each attestation against its registry digest. It does not
deploy.

The workflow has not run on GitHub in this checkout. No GitHub package,
attestation, tag-protection, environment, visibility, or Actions settings were
inspected or changed. Until an authorized repository administrator configures
the required settings, leave `QUOTIVUS_RELEASE_ENABLED` unset or set to a value
other than `true`.

The tag trigger and repository variable are workflow gates only. Neither
prevents an authorized or compromised actor from creating, moving, or deleting
a Git tag. A protected `v*.*.*` tag ruleset must restrict creation to named
release maintainers and block updates/deletions. The `quotivus-container-release`
environment must require approval from authorized reviewers (with prevention
of self-review where available) and restrict deployments to version tags.
Those settings must be confirmed by an administrator before enabling releases.

## Repository and GHCR naming

The current local Git remote is a filesystem path. The release inventory says
`https://github.com/rufatgit/test-quotebos`, while the existing recovery build
script and README label examples say `https://github.com/quotivus/quotivus`.
Those values conflict, so the workflow does not hard-code an owner or claim
that either repository is authoritative. It uses the actual GitHub Actions
context at runtime and proposes these package names:

```text
ghcr.io/<github.repository_owner>/quotivus-backend-auth-recovery
ghcr.io/<github.repository_owner>/quotivus-migrator
```

Confirm the canonical GitHub repository and package namespace before enabling
the release variable. The package visibility and repository association also
require an administrator decision. Consumers must use the recorded
`@sha256:` image references; release and commit tags are lookup labels and are
not treated as immutable.

## Required repository configuration

Before enabling releases, an authorized administrator must:

1. Confirm the canonical repository owner/name and approve the two GHCR package
   names above.
2. Configure a tag ruleset for `v*.*.*` that restricts tag creation to
   authorized release maintainers and blocks tag update/deletion.
3. Configure the `quotivus-container-release` GitHub Environment with required
   reviewer approval and an allowed tag pattern of `v*.*.*`. The workflow
   references this environment, but a newly created environment has no such
   protection until settings are applied.
4. Set the repository Actions default token permission to read-only, permit the
   SHA-pinned actions used by the workflow, and enable artifact attestations
   for the repository. GitHub documents artifact attestations for public
   repositories on current plans; private/internal repositories require
   GitHub Enterprise Cloud. Verify the actual plan and policy before enabling
   this workflow.
5. Create or associate the GHCR packages with the repository and decide their
   visibility. The workflow uses `GITHUB_TOKEN`, so no user-created registry
   secret is required. Package settings must allow the release workflow's
   `packages: write` and later read access.
6. Only after these checks, set repository variable
   `QUOTIVUS_RELEASE_ENABLED=true`.

Do not grant extra permissions to CI jobs. In the release workflow, the build
job has `contents: read` only; the publish job adds `packages: write`; only the
attestation job receives `id-token: write` and `attestations: write`; and the
verification job receives read access only. The attestation job also has
`packages: write` so it can push the image-bound attestation to GHCR. It sets
`create-storage-record: false`, so it does not request `artifact-metadata`.

## Build and verification behavior

The build matrix creates recovery images for `linux/amd64` and `linux/arm64`,
and a migration image for `linux/arm64`. It uses the existing digest-pinned
Python base, recovery hash lock, migration hash lock, and Dockerfile-specific
context restrictions. Build outputs travel between jobs as short-retention
workflow artifacts. Only the publish job can write to GHCR.

The publish job pushes architecture-specific recovery images and the
ARM64 migration image, assembles the recovery multi-platform index, and
computes each registry digest as SHA-256 over the exact raw bytes returned by
`imagetools inspect --raw` for the published reference. The index verification
fetches raw bytes by the immutable index digest, recomputes that digest, and
checks that its AMD64 and ARM64 descriptors equal the separately published
manifest digests. The migration digest comes from its pushed ARM64 image tag;
verification fetches the same digest and checks the pulled image architecture.
This establishes local workflow consistency; GHCR's actual response and
attestation subject binding can only be confirmed by a successful hosted run.
The workflow passes
those digest references to the attestation job. Syft generates SPDX JSON SBOMs
for each platform image, and GitHub `actions/attest` creates provenance
attestations for the recovery index and all three image manifests, plus SBOM
attestations for each platform manifest. The final job checks the recovery
index contains exactly `linux/amd64` and `linux/arm64`, then verifies the
GitHub/registry attestations with `gh attestation verify`. Any missing image,
unexpected platform, missing attestation, identity mismatch, or verification
failure fails the workflow.

The generated GitHub attestations are cryptographically verifiable claims
about the workflow identity and image digest. They do not prove the application
is secure, make the build reproducible, or establish SLSA Build L1/L2/L3
conformance. Review the certificate identity, source ref, workflow path,
verified timestamps, SBOM, and source changes before accepting a release.
GitHub's CLI verifies the attestation certificate and expected predicate type;
its workflow-supplied predicate content still needs policy review.

Evidence states must remain distinct: CI results show tests passed; the local
in-toto Statements and local migration record are unsigned, self-asserted
records; GitHub-generated SPDX SBOMs describe package contents; GitHub artifact
attestations are signed claims; and an artifact counts as a verified trusted
release only after the hosted workflow succeeds and an independent verifier
confirms its digest, subject, repository, signer workflow, OIDC issuer, and
predicate. No hosted release or GitHub attestation currently exists here.

## Local structural checks

Use a disposable Python environment. No GitHub publication or signature is
created by these commands:

```powershell
py -3.14 -m venv $env:TEMP\quotivus-release-verify
$py = "$env:TEMP\quotivus-release-verify\Scripts\python.exe"
& $py -m pip install -r backend/requirements-dev.txt -r backend/recovery-provenance/requirements-workflow-validation.txt
& $py -m unittest backend/recovery-provenance/test_release_workflow_structure.py -v
& $py backend/recovery-provenance/test_local_build_provenance.py -v
& $py backend/recovery-provenance/local_build_provenance.py validate backend/recovery-provenance/artifacts/local-build-provenance-20261219T090233Z.json
```

Delete only the temporary environment created by this command after validation.
The tests inspect YAML structure, full-SHA action references, release trigger,
job dependency order, build platforms, and permission boundaries. They do not
run a GitHub-hosted workflow or prove that repository settings are configured.
