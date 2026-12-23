<#
.SYNOPSIS
    Reproducible build for the Quotivus authentication recovery image.

.DESCRIPTION
    Builds linux/amd64 and linux/arm64 OCI archives with:
      - Digest-pinned base image (python:3.14.4-slim)
      - Hash-enforced dependency installation (--require-hashes via Dockerfile)
      - BuildKit provenance and SBOM attestations preserved in OCI archives
      - Accurate OCI labels describing the working-tree source snapshot
      - Output to dated OCI tar archives; never overwrites existing images or tags

    Does NOT use --load (which discards attestation manifests).
    Does NOT push to any registry.
    Does NOT modify, stage, commit or deploy anything.

.NOTES
    Run from the repository root.
    Requires: docker, docker buildx, BuildKit >= 0.11, PowerShell 5.1+

.EXAMPLE
    # Verify inputs only, skip build:
    pwsh backend/recovery-provenance/build-recovery.ps1 -VerifyOnly

    # Full build:
    pwsh backend/recovery-provenance/build-recovery.ps1
#>
param(
    [switch]$VerifyOnly,
    [string]$ManifestPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# ---------------------------------------------------------------------------
# Helper: SHA-256 via .NET directly (avoids PS 5.1 Get-FileHash / Resolve-Path
# MAX_PATH bug that fires when CWD path is long).
# ---------------------------------------------------------------------------
function Get-FileSHA256 {
    param([string]$FilePath)
    $sha    = [System.Security.Cryptography.SHA256]::Create()
    $stream = [System.IO.File]::OpenRead($FilePath)
    try {
        $bytes = $sha.ComputeHash($stream)
        return ([System.BitConverter]::ToString($bytes) -replace '-', '').ToLower()
    }
    finally {
        $stream.Close()
        $sha.Dispose()
    }
}

# ---------------------------------------------------------------------------
# 0. Paths
# ---------------------------------------------------------------------------
# Use [IO.Path]::GetFullPath to avoid PS 5.1 Resolve-Path MAX_PATH issues.
$SCRIPT_DIR  = $PSScriptRoot
$REPO_ROOT   = [System.IO.Path]::GetFullPath((Join-Path $SCRIPT_DIR "..\.." ))
$BACKEND_DIR = [System.IO.Path]::GetFullPath((Join-Path $REPO_ROOT  "backend"))
$DEFAULT_MANIFEST_PATH = [System.IO.Path]::GetFullPath((Join-Path $SCRIPT_DIR "source-manifest.json"))
if ([string]::IsNullOrWhiteSpace($ManifestPath)) {
    $MANIFEST_PATH = $DEFAULT_MANIFEST_PATH
}
elseif ([System.IO.Path]::IsPathRooted($ManifestPath)) {
    $MANIFEST_PATH = [System.IO.Path]::GetFullPath($ManifestPath)
}
else {
    $MANIFEST_PATH = [System.IO.Path]::GetFullPath((Join-Path $REPO_ROOT $ManifestPath))
}
if ([System.IO.Path]::GetDirectoryName($MANIFEST_PATH) -ne $SCRIPT_DIR) {
    Write-Error "Manifest must be directly inside $SCRIPT_DIR"
    exit 1
}
if (($MANIFEST_PATH -ne $DEFAULT_MANIFEST_PATH) -and
    ((Split-Path $MANIFEST_PATH -Leaf) -notmatch '^source-manifest-release-[0-9]{8}T[0-9]{6}Z\.json$')) {
    Write-Error "Alternate manifests must use source-manifest-release-<UTC timestamp>.json"
    exit 1
}
$OUT_DIR       = [System.IO.Path]::GetFullPath((Join-Path $SCRIPT_DIR "artifacts"))

Write-Host ""
Write-Host "=== Quotivus Recovery Image -- Reproducible Build ===" -ForegroundColor Cyan
Write-Host "    Repo root : $REPO_ROOT"
Write-Host "    Backend   : $BACKEND_DIR"
Write-Host "    Manifest  : $MANIFEST_PATH"
Write-Host "    Output    : $OUT_DIR"
Write-Host ""

# ---------------------------------------------------------------------------
# 1. Verify source inputs against the manifest
# ---------------------------------------------------------------------------
Write-Host "[1/5] Verifying source inputs..." -ForegroundColor Yellow

if (-not (Test-Path $MANIFEST_PATH)) {
    Write-Error "source-manifest.json not found at $MANIFEST_PATH"
    exit 1
}

$manifest = Get-Content $MANIFEST_PATH -Raw | ConvertFrom-Json
$failures  = @()

foreach ($entry in $manifest.build_inputs) {
    $rel  = $entry.path -replace '/', [System.IO.Path]::DirectorySeparatorChar
    $full = [System.IO.Path]::GetFullPath((Join-Path $REPO_ROOT $rel))
    if (-not (Test-Path $full)) {
        $failures += "MISSING  $($entry.path)"
        continue
    }
    $actual = Get-FileSHA256 $full
    if ($actual -ne $entry.sha256) {
        $failures += "HASH MISMATCH  $($entry.path)"
        $failures += "  expected: $($entry.sha256)"
        $failures += "  actual:   $actual"
    }
    else {
        Write-Host "    OK  $($entry.path)" -ForegroundColor Green
    }
}

if ($failures.Count -gt 0) {
    Write-Host ""
    Write-Host "INPUT VERIFICATION FAILED:" -ForegroundColor Red
    foreach ($msg in $failures) { Write-Host "  $msg" -ForegroundColor Red }
    Write-Host ""
    Write-Host "The working tree has changed since the manifest was recorded." -ForegroundColor Red
    Write-Host "Update source-manifest.json before rebuilding." -ForegroundColor Red
    exit 1
}

Write-Host "    All $($manifest.build_inputs.Count) inputs verified." -ForegroundColor Green
Write-Host ""

if ($VerifyOnly) {
    Write-Host "[VerifyOnly] All inputs OK. Skipping build." -ForegroundColor Cyan
    exit 0
}

# ---------------------------------------------------------------------------
# 1b. Verify base-image digest against live registry
# ---------------------------------------------------------------------------
Write-Host "[1b/5] Verifying base-image digest against registry..." -ForegroundColor Yellow

$RECORDED_MANIFEST_LIST = $manifest.base_image.manifest_list_digest
$RECORDED_AMD64         = $manifest.base_image.platform_digests.'linux/amd64'
$RECORDED_ARM64         = $manifest.base_image.platform_digests.'linux/arm64/v8'
$BASE_TAG               = $manifest.base_image.tag

Write-Host "    Inspecting $BASE_TAG ..."
$inspectRaw = & docker buildx imagetools inspect $BASE_TAG 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Error "docker buildx imagetools inspect failed (exit $LASTEXITCODE). Cannot verify base digest."
    exit 1
}

# Extract digest from the first "Digest:" line in the output
$manifestListLine = $inspectRaw | Where-Object { $_ -match '^\s*Digest:\s+sha256:' } | Select-Object -First 1
if (-not $manifestListLine) {
    Write-Error "Could not parse manifest-list digest from imagetools output."
    exit 1
}
$LIVE_MANIFEST_LIST = $null
if ($manifestListLine -match 'Digest:\s+(sha256:[0-9a-f]{64})') {
    $LIVE_MANIFEST_LIST = $Matches[1]
}
if (-not $LIVE_MANIFEST_LIST) {
    Write-Error "Could not parse manifest-list digest from imagetools output."
    exit 1
}
# Extract per-platform digests: lines of the form
#   Name:  docker.io/library/python:3.14.4-slim@sha256:XXXX
# paired with the Platform: line that follows.
$LIVE_AMD64 = $null
$LIVE_ARM64 = $null
for ($i = 0; $i -lt $inspectRaw.Count; $i++) {
    if ($inspectRaw[$i] -match 'Platform:\s+linux/amd64\s*$') {
        # Walk backwards to find the Name: line for this block
        for ($j = $i - 1; $j -ge 0; $j--) {
            if ($inspectRaw[$j] -match 'Name:.*@(sha256:[0-9a-f]{64})') {
                $LIVE_AMD64 = $Matches[1]; break
            }
        }
    }
    if ($inspectRaw[$i] -match 'Platform:\s+linux/arm64') {
        for ($j = $i - 1; $j -ge 0; $j--) {
            if ($inspectRaw[$j] -match 'Name:.*@(sha256:[0-9a-f]{64})') {
                $LIVE_ARM64 = $Matches[1]; break
            }
        }
    }
}

$digestFailures = @()

if ($LIVE_MANIFEST_LIST -ne $RECORDED_MANIFEST_LIST) {
    $digestFailures += "  manifest-list : recorded=$RECORDED_MANIFEST_LIST  live=$LIVE_MANIFEST_LIST"
}
if ($LIVE_AMD64 -and ($LIVE_AMD64 -ne $RECORDED_AMD64)) {
    $digestFailures += "  linux/amd64   : recorded=$RECORDED_AMD64  live=$LIVE_AMD64"
} elseif (-not $LIVE_AMD64) {
    $digestFailures += "  linux/amd64   : could not parse live digest from registry output"
}
if ($LIVE_ARM64 -and ($LIVE_ARM64 -ne $RECORDED_ARM64)) {
    $digestFailures += "  linux/arm64   : recorded=$RECORDED_ARM64  live=$LIVE_ARM64"
} elseif (-not $LIVE_ARM64) {
    $digestFailures += "  linux/arm64   : could not parse live digest from registry output"
}

if ($digestFailures.Count -gt 0) {
    Write-Host ""
    Write-Host "BASE IMAGE DIGEST MISMATCH -- build halted:" -ForegroundColor Red
    foreach ($msg in $digestFailures) { Write-Host $msg -ForegroundColor Red }
    Write-Host ""
    Write-Host "The tag 'python:3.14.4-slim' no longer resolves to the recorded digest." -ForegroundColor Red
    Write-Host "Update source-manifest.json with the new digests before rebuilding." -ForegroundColor Red
    exit 1
}

Write-Host "    Manifest-list : $LIVE_MANIFEST_LIST  MATCH" -ForegroundColor Green
Write-Host "    linux/amd64   : $LIVE_AMD64  MATCH" -ForegroundColor Green
Write-Host "    linux/arm64   : $LIVE_ARM64  MATCH" -ForegroundColor Green
Write-Host ""

# ---------------------------------------------------------------------------
# 2. Establish build identity
# ---------------------------------------------------------------------------
Write-Host "[2/5] Establishing build identity..." -ForegroundColor Yellow

$SOURCE_COMMIT   = $manifest.source_snapshot.git_head_commit
$UNTRACKED_COUNT = ($manifest.build_inputs | Where-Object { $_.git_status -eq "untracked" }).Count
$SHORT_COMMIT    = $SOURCE_COMMIT.Substring(0, 12)

# Truthful revision descriptor: 13/18 files match HEAD, 5 are untracked.
# We do NOT claim the image represents HEAD alone.
$SOURCE_REVISION = "worktree-snapshot-${SHORT_COMMIT}-plus-${UNTRACKED_COUNT}untracked"

$BUILD_DATE = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")

# Digest-pinned base image (manifest-list digest, platform-agnostic).
$BASE_IMAGE_DIGEST = $manifest.base_image.manifest_list_digest
$BASE_IMAGE_REF    = "python:3.14.4-slim@${BASE_IMAGE_DIGEST}"

$LOCKFILE_SHA256 = (
    $manifest.build_inputs |
    Where-Object { $_.path -eq "backend/requirements-recovery.lock" }
).sha256

$MANIFEST_SHA256 = Get-FileSHA256 $MANIFEST_PATH
Write-Host "    Source commit  : $SOURCE_COMMIT"
Write-Host "    Build date     : $BUILD_DATE"
Write-Host "    Base image ref : $BASE_IMAGE_REF"
Write-Host "    Lockfile SHA256: $LOCKFILE_SHA256"
Write-Host "    Manifest SHA256: $MANIFEST_SHA256"
Write-Host ""

# ---------------------------------------------------------------------------
# 3. Prepare output directory
# ---------------------------------------------------------------------------
Write-Host "[3/5] Preparing output directory..." -ForegroundColor Yellow

New-Item -ItemType Directory -Path $OUT_DIR -Force | Out-Null

$DATE_TAG  = (Get-Date).ToString("yyyyMMddHHmm")
$AMD64_OUT = [System.IO.Path]::GetFullPath((Join-Path $OUT_DIR "quotivus-recovery-amd64-${DATE_TAG}.tar"))
$ARM64_OUT = [System.IO.Path]::GetFullPath((Join-Path $OUT_DIR "quotivus-recovery-arm64-${DATE_TAG}.tar"))
$RECORD_PATH = [System.IO.Path]::GetFullPath((Join-Path $OUT_DIR "build-record-${DATE_TAG}.json"))

if ((Test-Path $AMD64_OUT) -or (Test-Path $ARM64_OUT) -or (Test-Path $RECORD_PATH)) {
    Write-Error "An output for timestamp $DATE_TAG already exists -- refusing to overwrite. Retry in a later minute."
    exit 1
}

Write-Host "    AMD64 output : $AMD64_OUT"
Write-Host "    ARM64 output : $ARM64_OUT"
Write-Host ""

# ---------------------------------------------------------------------------
# 4. Build both platforms
# ---------------------------------------------------------------------------
Write-Host "[4/5] Building images..." -ForegroundColor Yellow

# OCI label arguments (identical for both platforms)
$LABEL_ARGS = @(
    "--label", "org.opencontainers.image.title=Quotivus Authentication Recovery API",
    "--label", "org.opencontainers.image.source=https://github.com/quotivus/quotivus@${SOURCE_COMMIT}",
    "--label", "org.opencontainers.image.revision=${SOURCE_REVISION}",
    "--label", "org.opencontainers.image.created=${BUILD_DATE}",
    "--label", "org.opencontainers.image.base.name=python:3.14.4-slim",
    "--label", "org.opencontainers.image.base.digest=${BASE_IMAGE_DIGEST}",
    "--label", "io.quotivus.artifact=authentication-recovery",
    "--label", "io.quotivus.lockfile.sha256=${LOCKFILE_SHA256}",
    "--label", "io.quotivus.source.manifest.sha256=${MANIFEST_SHA256}"
)

$COMMON_BUILD_ARGS = @(
    "--file",      "backend/Dockerfile.recovery",
    "--build-arg", "PYTHON_BASE_IMAGE=${BASE_IMAGE_REF}",
    "--build-arg", "RECOVERY_SOURCE_REVISION=${SOURCE_REVISION}",
    "--provenance=true",
    "--sbom=true"
) + $LABEL_ARGS

# --- AMD64 ---
Write-Host "    Building linux/amd64..." -ForegroundColor Cyan

$amd64BuildArgs = @(
    "buildx", "build",
    "--platform", "linux/amd64",
    "--output",   "type=oci,dest=${AMD64_OUT}"
) + $COMMON_BUILD_ARGS + @("backend")

Write-Host "    docker $($amd64BuildArgs -join ' ')"
& docker @amd64BuildArgs
if ($LASTEXITCODE -ne 0) {
    Write-Error "AMD64 build failed (exit code $LASTEXITCODE)"
    exit 1
}
Write-Host "    AMD64 build succeeded." -ForegroundColor Green
Write-Host ""

# --- ARM64 ---
Write-Host "    Building linux/arm64..." -ForegroundColor Cyan

$arm64BuildArgs = @(
    "buildx", "build",
    "--platform", "linux/arm64",
    "--output",   "type=oci,dest=${ARM64_OUT}"
) + $COMMON_BUILD_ARGS + @("backend")

Write-Host "    docker $($arm64BuildArgs -join ' ')"
& docker @arm64BuildArgs
if ($LASTEXITCODE -ne 0) {
    Write-Error "ARM64 build failed (exit code $LASTEXITCODE)"
    exit 1
}
Write-Host "    ARM64 build succeeded." -ForegroundColor Green
Write-Host ""

# ---------------------------------------------------------------------------
# 5. Verify artifacts and inspect OCI indices
# ---------------------------------------------------------------------------
Write-Host "[5/5] Verifying artifacts..." -ForegroundColor Yellow

# OCI archives from 'docker buildx --output type=oci' are tar files, not ZIP files.
# BuildKit writes a two-level structure:
#   index.json  ->  one manifest-list blob
#                     -> image manifest  (platform-specific)
#                     -> attestation-manifest  (vnd.docker.reference.type=attestation-manifest)
# We use tar.exe (available on Windows 10+) to extract blobs without unpacking the whole archive.

$TAR_EXE = "C:\Windows\System32\tar.exe"
if (-not (Test-Path $TAR_EXE)) {
    Write-Error "tar.exe not found at $TAR_EXE -- required for OCI archive inspection."
    exit 1
}

$artifactRecords = @()
$inspectTmp = [System.IO.Path]::GetFullPath((Join-Path $OUT_DIR "inspect-tmp"))
New-Item -ItemType Directory -Path $inspectTmp -Force | Out-Null

foreach ($ociTar in @($AMD64_OUT, $ARM64_OUT)) {
    if (-not (Test-Path $ociTar)) {
        Write-Error "Expected artifact not found: $ociTar"
        Remove-Item $inspectTmp -Recurse -Force -ErrorAction SilentlyContinue
        exit 1
    }

    $fi      = New-Object System.IO.FileInfo $ociTar
    $sizeMB  = [math]::Round($fi.Length / 1MB, 1)
    $tarHash = Get-FileSHA256 $ociTar
    $plat    = if ($ociTar -match "amd64") { "linux/amd64" } else { "linux/arm64" }
    $platTag = $plat -replace '/','_'
    $xDir    = [System.IO.Path]::GetFullPath((Join-Path $inspectTmp $platTag))
    New-Item -ItemType Directory -Path $xDir -Force | Out-Null

    Write-Host "    Platform : $plat"
    Write-Host "    File     : $(Split-Path $ociTar -Leaf)"
    Write-Host "    Size     : ${sizeMB} MB  ($($fi.Length) bytes)"
    Write-Host "    SHA256   : $tarHash"

    # --- Extract and parse index.json ---
    $tarOut = & $TAR_EXE --extract --file $ociTar --directory $xDir "index.json" 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Error "tar extraction of index.json failed for ${ociTar}: $tarOut"
        Remove-Item $inspectTmp -Recurse -Force -ErrorAction SilentlyContinue
        exit 1
    }
    $indexPath = Join-Path $xDir "index.json"
    if (-not (Test-Path $indexPath)) {
        Write-Error "index.json missing from OCI archive ${ociTar} -- the archive is malformed."
        Remove-Item $inspectTmp -Recurse -Force -ErrorAction SilentlyContinue
        exit 1
    }
    $topIndex = Get-Content $indexPath -Raw | ConvertFrom-Json

    # index.json has exactly one entry: the manifest-list blob
    if ($topIndex.manifests.Count -ne 1) {
        Write-Error "Unexpected index.json structure in ${ociTar}: expected 1 top entry, got $($topIndex.manifests.Count)"
        Remove-Item $inspectTmp -Recurse -Force -ErrorAction SilentlyContinue
        exit 1
    }
    $manifestListDigest = $topIndex.manifests[0].digest
    $blobHash           = $manifestListDigest -replace 'sha256:',''
    $blobEntry          = "blobs/sha256/$blobHash"

    # --- Extract and parse the manifest-list blob ---
    $tarOut2 = & $TAR_EXE --extract --file $ociTar --directory $xDir $blobEntry 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Error "tar extraction of manifest-list blob failed for ${ociTar}: $tarOut2"
        Remove-Item $inspectTmp -Recurse -Force -ErrorAction SilentlyContinue
        exit 1
    }
    $blobFile = Join-Path $xDir ($blobEntry -replace '/','\\')
    $innerIndex = Get-Content $blobFile -Raw | ConvertFrom-Json

    $imageManifests = $innerIndex.manifests | Where-Object {
        $annotationsProperty = $_.PSObject.Properties['annotations']
        (-not $annotationsProperty) -or
        ($null -eq $annotationsProperty.Value) -or
        ($annotationsProperty.Value.'vnd.docker.reference.type' -ne 'attestation-manifest')
    }
    $attestManifests = $innerIndex.manifests | Where-Object {
        $annotationsProperty = $_.PSObject.Properties['annotations']
        $annotationsProperty -and
        ($null -ne $annotationsProperty.Value) -and
        ($annotationsProperty.Value.'vnd.docker.reference.type' -eq 'attestation-manifest')
    }

    $innerTotal   = $innerIndex.manifests.Count
    $imageCount   = @($imageManifests).Count
    $attestCount  = @($attestManifests).Count

    Write-Host "    OCI manifest-list entries : $innerTotal"
    Write-Host "      Image manifests         : $imageCount"
    Write-Host "      Attestation manifests   : $attestCount"

    foreach ($m in @($imageManifests)) {
        $arch = if ($m.platform) { "$($m.platform.os)/$($m.platform.architecture)" } else { "unknown" }
        Write-Host "      Image    : $($m.digest)  arch=$arch" -ForegroundColor Green
    }
    foreach ($a in @($attestManifests)) {
        $ref = $a.annotations.'vnd.docker.reference.digest'
        Write-Host "      Attest   : $($a.digest)  for=$ref" -ForegroundColor Green
    }

    if ($attestCount -eq 0) {
        Write-Error "No attestation manifests found in ${ociTar} -- provenance/SBOM were not embedded. Rebuild with a BuildKit version that supports --provenance and --sbom."
        Remove-Item $inspectTmp -Recurse -Force -ErrorAction SilentlyContinue
        exit 1
    }

    Write-Host "    PASS: Attestations present." -ForegroundColor Green

    $artifactRecords += [ordered]@{
        platform                 = $plat
        file                     = (Split-Path $ociTar -Leaf)
        sha256                   = $tarHash
        bytes                    = $fi.Length
        manifest_list_digest     = $manifestListDigest
        image_manifest_digest    = (@($imageManifests) | Select-Object -First 1).digest
        attestation_manifest_digest = (@($attestManifests) | Select-Object -First 1).digest
        attestation_manifests    = $attestCount
    }

    Write-Host ""
}

Remove-Item $inspectTmp -Recurse -Force -ErrorAction SilentlyContinue

# ---------------------------------------------------------------------------
# Write build record
# ---------------------------------------------------------------------------
$record = [ordered]@{
    build_date             = $BUILD_DATE
    source_commit          = $SOURCE_COMMIT
    source_revision        = $SOURCE_REVISION
    source_manifest_sha256 = $MANIFEST_SHA256
    base_image_ref         = $BASE_IMAGE_REF
    base_image_digest      = $BASE_IMAGE_DIGEST
    lockfile_sha256        = $LOCKFILE_SHA256
    artifacts              = $artifactRecords
}

$recordJson = ($record | ConvertTo-Json -Depth 5) + [Environment]::NewLine
$recordTemp = [System.IO.Path]::Combine($OUT_DIR, ".build-record-${DATE_TAG}-$([Guid]::NewGuid().ToString('N')).tmp")
$recordBytes = (New-Object System.Text.UTF8Encoding($false)).GetBytes($recordJson)
$recordStream = $null
try {
    $recordStream = [System.IO.File]::Open(
        $recordTemp,
        [System.IO.FileMode]::CreateNew,
        [System.IO.FileAccess]::Write,
        [System.IO.FileShare]::None
    )
    $recordStream.Write($recordBytes, 0, $recordBytes.Length)
    $recordStream.Flush($true)
    $recordStream.Dispose()
    $recordStream = $null
    [System.IO.File]::Move($recordTemp, $RECORD_PATH)
}
finally {
    if ($null -ne $recordStream) { $recordStream.Dispose() }
    if (Test-Path $recordTemp) { Remove-Item -LiteralPath $recordTemp -Force }
}
Write-Host "    Build record written: $RECORD_PATH" -ForegroundColor Green

Write-Host ""
Write-Host "=== Build complete ===" -ForegroundColor Cyan
Write-Host ""
