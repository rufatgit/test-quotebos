#!/usr/bin/env python3
"""Create and validate self-asserted Quotivus local-build Statements."""
import argparse
import datetime as dt
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator, FormatChecker

PREDICATE_TYPE = "https://quotivus.com/attestations/local-build-provenance/v1"
BUILD_TYPE = "https://quotivus.com/buildtypes/docker-desktop-buildkit/v1"
STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
EXPECTED_PLATFORMS = {"linux/amd64", "linux/arm64"}
EXPECTED_BASE_PLATFORMS = {"linux/amd64", "linux/arm64/v8"}
EXPECTED_INPUTS = {
    "backend/Dockerfile.recovery", "backend/Dockerfile.recovery.dockerignore",
    "backend/requirements-recovery.in", "backend/requirements-recovery.lock",
    "backend/recovery.py", "backend/auth.py", "backend/base.py",
    "backend/database.py", "backend/database_identity.py", "backend/main.py",
    "backend/models.py", "backend/rate_limit.py", "backend/schemas.py",
    "backend/session_config.py", "backend/routers/author.py",
    "backend/routers/collection.py", "backend/routers/quote.py",
    "backend/routers/user.py",
}
ROOT = Path(__file__).resolve().parents[2]
PROV = ROOT / "backend" / "recovery-provenance"
ARTIFACTS = PROV / "artifacts"
SCHEMA_PATH = PROV / "local-build-provenance.schema.json"
SHA256_RE = re.compile(r"^sha256:([0-9a-f]{64})$")
HEX_RE = re.compile(r"^[0-9a-f]{64}$")
RFC3339_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[Tt](\d{2}:\d{2}:\d{2})(\.\d+)?([Zz]|[+-]\d{2}:\d{2})$")
PLATFORM_RE = re.compile(r"^linux/(?:amd64|arm64)$")
OCI_INDEX = "application/vnd.oci.image.index.v1+json"
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
OCI_CONFIG = "application/vnd.oci.image.config.v1+json"
OCI_ATTESTATION = "application/vnd.docker.attestation.manifest.v1+json"


class ProvenanceError(ValueError):
    pass


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def utc_now():
    return dt.datetime.now(dt.timezone.utc)


def _within(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def safe_relative_file(root, raw, label):
    """Resolve an untrusted relative POSIX path and enforce root containment."""
    if not isinstance(raw, str) or not raw or "\\" in raw:
        raise ProvenanceError(f"{label}: expected a non-empty canonical relative POSIX path")
    posix = PurePosixPath(raw)
    if posix.is_absolute() or PureWindowsPath(raw).is_absolute() or any(p in ("", ".", "..") for p in raw.split("/")):
        raise ProvenanceError(f"{label}: absolute, traversal, or non-canonical path rejected: {raw!r}")
    resolved_root = Path(root).resolve(strict=True)
    candidate = resolved_root.joinpath(*posix.parts)
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ProvenanceError(f"{label}: cannot resolve {raw!r}: {exc}") from exc
    if not _within(resolved, resolved_root):
        raise ProvenanceError(f"{label}: path escapes permitted root: {raw!r}")
    if not resolved.is_file():
        raise ProvenanceError(f"{label}: expected regular file: {raw!r}")
    return resolved


def safe_absolute_file(path, root, label):
    """Accept a caller-supplied path only when its resolved file stays under root."""
    p = Path(path)
    try:
        resolved_root = Path(root).resolve(strict=True)
        resolved = p.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ProvenanceError(f"{label}: cannot resolve path: {exc}") from exc
    if not _within(resolved, resolved_root) or not resolved.is_file():
        raise ProvenanceError(f"{label}: path must be a regular file inside {resolved_root}")
    return resolved


def _load_json(path, label):
    try:
        raw = path.read_bytes()
        value = _strict_json_loads(raw.decode("utf-8-sig"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ProvenanceError(f"{label}: invalid or unreadable JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ProvenanceError(f"{label}: expected a JSON object")
    return value, raw


def _strict_json_loads(text):
    def unique_pairs(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(f"duplicate JSON object key: {key}")
            obj[key] = value
        return obj
    def reject_constant(value):
        raise ValueError(f"invalid JSON constant {value}")
    return json.loads(text, object_pairs_hook=unique_pairs, parse_constant=reject_constant)


def _strict_datetime(value):
    match = RFC3339_RE.fullmatch(value) if isinstance(value, str) else None
    if not match:
        return False
    try:
        date, clock, fraction, zone = match.groups()
        if clock.endswith(":60"):
            clock = clock[:-2] + "59"  # RFC 3339 permits a leap-second value.
        normalized = date + "T" + clock + (fraction or "") + ("+00:00" if zone.lower() == "z" else zone)
        dt.datetime.fromisoformat(normalized)
        return True
    except ValueError:
        return False


FORMAT_CHECKER = FormatChecker()


@FORMAT_CHECKER.checks("date-time")
def _check_datetime(value):
    return _strict_datetime(value)


@FORMAT_CHECKER.checks("uri")
def _check_uri(value):
    if not isinstance(value, str):
        return True
    try:
        parsed = urlsplit(value)
        return bool(parsed.scheme and parsed.netloc and " " not in value)
    except ValueError:
        return False


def _schema_validator(schema_path):
    schema, _ = _load_json(schema_path, "predicate schema")
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FORMAT_CHECKER)


STATEMENT_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object", "additionalProperties": False,
    "required": ["_type", "subject", "predicateType", "predicate"],
    "properties": {
        "_type": {"const": STATEMENT_TYPE},
        "predicateType": {"const": PREDICATE_TYPE, "format": "uri"},
        "subject": {"type": "array", "minItems": 1, "items": {
            "type": "object", "additionalProperties": False, "required": ["name", "digest"],
            "properties": {"name": {"type": "string", "minLength": 1}, "digest": {
                "type": "object", "additionalProperties": False, "required": ["sha256"],
                "properties": {"sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"}}}}}},
        "predicate": {"type": "object"},
    },
}


def validate_statement(statement, schema_path=SCHEMA_PATH):
    """Validate the in-toto envelope and custom predicate with Draft 2020-12."""
    errors = []
    try:
        Draft202012Validator(STATEMENT_SCHEMA, format_checker=FORMAT_CHECKER).validate(statement)
        errors.extend(f"predicate: {e.message}" for e in _schema_validator(schema_path).iter_errors(statement["predicate"]))
    except Exception as exc:
        if hasattr(exc, "message"):
            errors.append(f"statement: {exc.message}")
        else:
            errors.append(f"schema validation failed: {exc}")
    if not errors:
        names = [s["name"] for s in statement["subject"]]
        if len(names) != len(set(names)):
            errors.append("statement: duplicate subject names")
        predicate = statement["predicate"]
        platform_artifacts = predicate.get("artifacts", [])
        platforms = [item.get("platform") for item in platform_artifacts if isinstance(item, dict)]
        if set(platforms) != EXPECTED_PLATFORMS or len(platforms) != len(EXPECTED_PLATFORMS):
            errors.append("predicate: expected exactly one artifact for each supported platform")
        subject_by_name = {item["name"]: item["digest"]["sha256"] for item in statement["subject"]}
        artifact_names = [item.get("archiveName") for item in platform_artifacts if isinstance(item, dict)]
        if len(artifact_names) != len(subject_by_name) or set(artifact_names) != set(subject_by_name):
            errors.append("predicate artifacts and Statement subjects do not correspond one-to-one")
        else:
            for item in platform_artifacts:
                archive_digest = item.get("archiveSha256", "").removeprefix("sha256:")
                if subject_by_name.get(item["archiveName"]) != archive_digest:
                    errors.append(f"subject digest does not bind artifact {item['archiveName']}")
        if "runDetails" in predicate or "builder" in predicate:
            errors.append("predicate: SLSA builder identity fields are prohibited")
        assertions = predicate.get("assertions", {})
        if assertions.get("slsaConformance") != "none-claimed":
            errors.append("predicate: SLSA conformance must be none-claimed")
    return errors


def _expect_keys(obj, required, label):
    if not isinstance(obj, dict) or set(obj) != set(required):
        raise ProvenanceError(f"{label}: expected exactly keys {sorted(required)}")


def _validate_manifest(manifest):
    _expect_keys(manifest, {"_comment", "_generated", "_generator", "source_snapshot", "base_image", "build_inputs", "summary"}, "source manifest")
    snapshot = manifest["source_snapshot"]
    _expect_keys(snapshot, {"git_branch", "git_head_commit", "git_head_message", "git_head_date", "working_tree_state", "note"}, "source snapshot")
    if not isinstance(snapshot["git_head_commit"], str) or not re.fullmatch(r"[0-9a-f]{40}", snapshot["git_head_commit"]):
        raise ProvenanceError("source manifest has malformed Git commit")
    base = manifest["base_image"]
    _expect_keys(base, {"tag", "registry", "manifest_list_digest", "platform_digests", "python_version", "python_source_sha256", "base_os", "upstream_source", "verification_method"}, "base image")
    if not isinstance(manifest["build_inputs"], list):
        raise ProvenanceError("source manifest build_inputs must be an array")
    paths = []
    for i, entry in enumerate(manifest["build_inputs"]):
        _expect_keys(entry, {"path", "sha256", "bytes", "git_status", "role", "note"} if "note" in entry else {"path", "sha256", "bytes", "git_status", "role"}, f"build_inputs[{i}]")
        if not isinstance(entry["path"], str) or not HEX_RE.fullmatch(str(entry["sha256"])) or not isinstance(entry["bytes"], int) or isinstance(entry["bytes"], bool) or entry["bytes"] < 0:
            raise ProvenanceError(f"build_inputs[{i}]: malformed path, digest, or byte count")
        if entry["git_status"] not in ("untracked", "tracked-clean", "tracked-modified"):
            raise ProvenanceError(f"build_inputs[{i}]: unsupported Git status")
        paths.append(entry["path"])
    if len(paths) != len(set(paths)):
        raise ProvenanceError("source manifest contains duplicate build-input paths")
    if set(paths) != EXPECTED_INPUTS:
        raise ProvenanceError(f"source manifest input set differs; missing={sorted(EXPECTED_INPUTS-set(paths))}, unexpected={sorted(set(paths)-EXPECTED_INPUTS)}")
    if not isinstance(base["platform_digests"], dict) or set(base["platform_digests"]) != EXPECTED_BASE_PLATFORMS:
        raise ProvenanceError("source manifest base-image platform set is unexpected")
    if any(not isinstance(digest, str) or not SHA256_RE.fullmatch(digest) for digest in base["platform_digests"].values()):
        raise ProvenanceError("source manifest has malformed base-image platform digest")
    summary = manifest["summary"]
    _expect_keys(summary, {"total_files", "untracked_files", "tracked_clean_files", "tracked_modified_files", "lockfile_packages", "lockfile_hashes", "require_hashes_enforced"}, "source summary")
    counts = {state: sum(1 for entry in manifest["build_inputs"] if entry["git_status"] == state)
              for state in ("untracked", "tracked-clean", "tracked-modified")}
    if (summary["total_files"] != len(paths) or summary["untracked_files"] != counts["untracked"] or
            summary["tracked_clean_files"] != counts["tracked-clean"] or summary["tracked_modified_files"] != counts["tracked-modified"] or
            summary["require_hashes_enforced"] is not True):
        raise ProvenanceError("source manifest summary is inconsistent with its build inputs")


def _validate_record(record):
    _expect_keys(record, {"build_date", "source_commit", "source_revision", "source_manifest_sha256", "base_image_ref", "base_image_digest", "lockfile_sha256", "artifacts"}, "build record")
    if not isinstance(record["source_commit"], str) or not re.fullmatch(r"[0-9a-f]{40}", record["source_commit"]):
        raise ProvenanceError("build record has malformed source commit")
    if not isinstance(record["source_revision"], str) or not _strict_datetime(record["build_date"]):
        raise ProvenanceError("build record has malformed revision or build timestamp")
    for key in ("source_manifest_sha256", "lockfile_sha256"):
        if not isinstance(record[key], str) or not HEX_RE.fullmatch(record[key]):
            raise ProvenanceError(f"build record has malformed {key}")
    if not isinstance(record["artifacts"], list) or len(record["artifacts"]) != len(EXPECTED_PLATFORMS):
        raise ProvenanceError("build record must contain exactly the expected platform artifacts")
    platforms = []
    for i, item in enumerate(record["artifacts"]):
        _expect_keys(item, {"platform", "file", "sha256", "bytes", "manifest_list_digest", "image_manifest_digest", "attestation_manifest_digest", "attestation_manifests"}, f"artifacts[{i}]")
        if item["platform"] not in EXPECTED_PLATFORMS or not HEX_RE.fullmatch(str(item["sha256"])):
            raise ProvenanceError(f"artifacts[{i}]: malformed platform or archive digest")
        platforms.append(item["platform"])
    if set(platforms) != EXPECTED_PLATFORMS or len(platforms) != len(set(platforms)):
        raise ProvenanceError("build record has duplicate or missing platforms")


def _digest_descriptor(desc, blobs, label, expected_media=None):
    if not isinstance(desc, dict) or not {"mediaType", "digest", "size"}.issubset(desc):
        raise ProvenanceError(f"{label}: malformed descriptor")
    if not isinstance(desc["mediaType"], str) or not desc["mediaType"]:
        raise ProvenanceError(f"{label}: malformed mediaType")
    if expected_media and desc["mediaType"] != expected_media:
        raise ProvenanceError(f"{label}: unexpected mediaType")
    match = SHA256_RE.fullmatch(str(desc["digest"]))
    if not match or not isinstance(desc["size"], int) or isinstance(desc["size"], bool) or desc["size"] < 0:
        raise ProvenanceError(f"{label}: malformed digest or size")
    digest = match.group(1)
    if digest not in blobs:
        raise ProvenanceError(f"{label}: referenced blob {desc['digest']} is missing")
    data = blobs[digest]
    if sha256_bytes(data) != digest or len(data) != desc["size"]:
        raise ProvenanceError(f"{label}: blob digest or size mismatch")
    return digest, data


def inspect_oci_archive(path, expected_platform):
    """Verify OCI tar paths, all blob hashes, index relationships and config platform."""
    blobs = {}
    members = {}
    try:
        source = io.BytesIO(path) if isinstance(path, bytes) else path
        if isinstance(source, io.BytesIO):
            archive_context = tarfile.open(fileobj=source, mode="r:*")
        else:
            archive_context = tarfile.open(source, mode="r:*")
        with archive_context as archive:
            for member in archive.getmembers():
                name = member.name
                pure = PurePosixPath(name)
                if pure.is_absolute() or ".." in pure.parts or "\\" in name or name.startswith("./"):
                    raise ProvenanceError(f"OCI archive contains unsafe path {name!r}")
                if name in members:
                    raise ProvenanceError(f"OCI archive contains duplicate member {name!r}")
                if member.isdir():
                    if name.rstrip("/") not in ("blobs", "blobs/sha256"):
                        raise ProvenanceError(f"OCI archive contains unexpected directory {name!r}")
                    members[name] = None
                    continue
                if not member.isfile():
                    raise ProvenanceError(f"OCI archive contains non-regular member {name!r}")
                extracted = archive.extractfile(member)
                if extracted is None:
                    raise ProvenanceError(f"OCI archive member unreadable: {name}")
                data = extracted.read()
                members[name] = data
                if name in ("index.json", "oci-layout"):
                    continue
                match = re.fullmatch(r"blobs/sha256/([0-9a-f]{64})", name)
                if not match:
                    raise ProvenanceError(f"OCI archive contains unexpected file {name!r}")
                digest = match.group(1)
                if digest in blobs:
                    raise ProvenanceError(f"OCI archive contains duplicate blob digest {digest}")
                if sha256_bytes(data) != digest:
                    raise ProvenanceError(f"OCI blob content does not match path digest {digest}")
                blobs[digest] = data
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise ProvenanceError(f"malformed OCI archive: {exc}") from exc
    if "index.json" not in members or "oci-layout" not in members:
        raise ProvenanceError("OCI archive lacks index.json or oci-layout")
    if _parse_json_bytes(members["oci-layout"], "OCI layout").get("imageLayoutVersion") != "1.0.0":
        raise ProvenanceError("OCI layout version is malformed or unsupported")
    top = _parse_json_bytes(members["index.json"], "OCI index.json")
    if top.get("schemaVersion") != 2 or top.get("mediaType") != OCI_INDEX or not isinstance(top.get("manifests"), list) or len(top["manifests"]) != 1:
        raise ProvenanceError("OCI archive top-level index must reference exactly one nested OCI index")
    top_digest, nested_bytes = _digest_descriptor(top["manifests"][0], blobs, "top-level index", OCI_INDEX)
    nested = _parse_json_bytes(nested_bytes, "nested OCI index")
    if nested.get("schemaVersion") != 2 or nested.get("mediaType") != OCI_INDEX or not isinstance(nested.get("manifests"), list):
        raise ProvenanceError("nested OCI index is malformed")
    image_descs, attest_descs = [], []
    seen = set()
    for desc in nested["manifests"]:
        digest, raw = _digest_descriptor(desc, blobs, "nested index descriptor", OCI_MANIFEST)
        if digest in seen:
            raise ProvenanceError("nested OCI index has duplicate manifest descriptors")
        seen.add(digest)
        annotations = desc.get("annotations", {})
        if not isinstance(annotations, dict):
            raise ProvenanceError("OCI descriptor annotations must be an object")
        if annotations.get("vnd.docker.reference.type") == "attestation-manifest":
            attest_descs.append((desc, digest, raw))
        else:
            image_descs.append((desc, digest, raw))
    if len(image_descs) != 1 or len(attest_descs) != 1:
        raise ProvenanceError("nested OCI index must contain exactly one image and one attestation descriptor")
    image_desc, image_digest, image_raw = image_descs[0]
    attest_desc, attest_digest, attest_raw = attest_descs[0]
    os_name, architecture = expected_platform.split("/")
    platform = image_desc.get("platform")
    if not isinstance(platform, dict) or platform.get("os") != os_name or platform.get("architecture") != architecture:
        raise ProvenanceError("OCI image descriptor platform does not match expected platform")
    image = _parse_json_bytes(image_raw, "OCI image manifest")
    if image.get("schemaVersion") != 2 or image.get("mediaType") != OCI_MANIFEST:
        raise ProvenanceError("OCI image manifest is malformed")
    config_desc = image.get("config")
    _, config_raw = _digest_descriptor(config_desc, blobs, "image config", OCI_CONFIG)
    config = _parse_json_bytes(config_raw, "OCI image config")
    if config.get("os") != os_name or config.get("architecture") != architecture:
        raise ProvenanceError("OCI image config platform does not match expected platform")
    if platform.get("variant") != config.get("variant"):
        raise ProvenanceError("OCI image descriptor variant differs from image config")
    if architecture == "arm64" and config.get("variant") not in (None, "v8"):
        raise ProvenanceError("OCI arm64 image config has unexpected variant")
    layers = image.get("layers")
    if not isinstance(layers, list):
        raise ProvenanceError("OCI image manifest layers must be an array")
    for i, layer in enumerate(layers):
        _digest_descriptor(layer, blobs, f"image layer {i}")
    attestation = _parse_json_bytes(attest_raw, "OCI attestation manifest")
    if attestation.get("schemaVersion") != 2 or attestation.get("mediaType") != OCI_MANIFEST or attestation.get("artifactType") != OCI_ATTESTATION:
        raise ProvenanceError("OCI attestation manifest is malformed")
    subject = attestation.get("subject", {})
    if not isinstance(subject, dict):
        raise ProvenanceError("OCI attestation subject is malformed")
    att_platform = attest_desc.get("platform")
    if not isinstance(att_platform, dict) or att_platform.get("os") != "unknown" or att_platform.get("architecture") != "unknown":
        raise ProvenanceError("OCI attestation descriptor has invalid platform metadata")
    if subject.get("digest") != "sha256:" + image_digest or subject.get("size") != image_desc["size"]:
        raise ProvenanceError("OCI attestation subject does not reference the image manifest")
    _digest_descriptor(attestation.get("config"), blobs, "attestation config", "application/vnd.oci.empty.v1+json")
    att_layers = attestation.get("layers", [])
    if not isinstance(att_layers, list) or not att_layers:
        raise ProvenanceError("OCI attestation manifest must contain attestation layers")
    for i, layer in enumerate(att_layers):
        _digest_descriptor(layer, blobs, f"attestation layer {i}")
    if attest_desc.get("annotations", {}).get("vnd.docker.reference.digest") != "sha256:" + image_digest:
        raise ProvenanceError("OCI attestation descriptor does not reference the image manifest")
    referenced = {top_digest, image_digest, attest_digest}
    for desc in (image["config"], *layers, attestation["config"], *attestation.get("layers", [])):
        referenced.add(desc["digest"].split(":", 1)[1])
    if set(blobs) != referenced:
        raise ProvenanceError("OCI archive contains unreferenced or unaccounted blobs")
    return {"nestedIndexDigest": "sha256:" + top_digest,
            "imageManifestDigest": "sha256:" + image_digest,
            "attestationManifestDigest": "sha256:" + attest_digest}


def _parse_json_bytes(data, label):
    try:
        value = _strict_json_loads(data.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise ProvenanceError(f"{label}: invalid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ProvenanceError(f"{label}: expected JSON object")
    return value


def _git_facts(root, expected_commit, build_inputs):
    def run(*args):
        result = subprocess.run(["git", "-C", str(root), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        if result.returncode:
            raise ProvenanceError(f"cannot verify Git state ({args[0]}): {result.stderr.decode(errors='replace').strip()}")
        return result.stdout
    head = run("rev-parse", "HEAD").decode("ascii", errors="strict").strip()
    if head != expected_commit:
        raise ProvenanceError("actual Git HEAD differs from source-manifest commit")
    branch = run("branch", "--show-current").decode("utf-8", errors="strict").strip()
    message = run("log", "-1", "--format=%s").decode("utf-8", errors="strict").strip()
    commit_date = run("log", "-1", "--format=%cI").decode("ascii", errors="strict").strip()
    status = run("status", "--porcelain=v1", "--untracked-files=all")
    input_status = {}
    for line in status.decode("utf-8", errors="strict").splitlines():
        if len(line) < 4:
            raise ProvenanceError("Git returned malformed porcelain status")
        code, path = line[:2], line[3:]
        if code == "??":
            input_status[path] = "untracked"
        elif code == "  ":
            input_status[path] = "tracked-clean"
        else:
            input_status[path] = "tracked-modified"
    for entry in build_inputs:
        actual = input_status.get(entry["path"], "tracked-clean")
        if actual != entry["git_status"]:
            raise ProvenanceError(f"source-manifest Git status is stale for {entry['path']}: declared={entry['git_status']} actual={actual}")
    return {"headCommit": head, "branch": branch, "commitMessage": message, "commitDate": commit_date,
            "workingTreeClean": len(status) == 0,
            "statusPorcelainSha256": "sha256:" + sha256_bytes(status), "statusEntryCount": len(status.splitlines())}


def _atomic_create(path, data):
    """Write and fsync a same-directory temp, then atomically link exclusively."""
    path = Path(path)
    fd, temp_name = tempfile.mkstemp(prefix=".local-build-provenance-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            view = memoryview(data)
            while view:
                written = os.write(stream.fileno(), view)
                if written <= 0:
                    raise OSError("short write while creating provenance")
                view = view[written:]
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temp_name, path)  # Atomic, exclusive destination creation.
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def generate(record_path, manifest_path, output_dir, command,
             repository_root=ROOT, artifacts_root=ARTIFACTS, schema_path=SCHEMA_PATH):
    root = Path(repository_root).resolve(strict=True)
    artifact_root = Path(artifacts_root).resolve(strict=True)
    if not _within(artifact_root, root):
        raise ProvenanceError("permitted artifacts directory must be inside repository root")
    record_file = safe_absolute_file(record_path, artifact_root, "build record")
    manifest_file = safe_absolute_file(manifest_path, root, "source manifest")
    if record_file.parent != artifact_root or not re.fullmatch(r"build-record-[0-9]{12}\.json", record_file.name):
        raise ProvenanceError("build record must be a timestamped file directly inside artifacts/")
    expected_manifest = (root / "backend" / "recovery-provenance" / "source-manifest.json").resolve()
    release_manifest_name = re.fullmatch(
        r"source-manifest-release-[0-9]{8}T[0-9]{6}Z\.json", manifest_file.name
    )
    if manifest_file != expected_manifest and not (
        manifest_file.parent == expected_manifest.parent and release_manifest_name
    ):
        raise ProvenanceError(
            "source manifest must be the historical source-manifest.json or a timestamped "
            "source-manifest-release-*.json beside it"
        )
    out_dir = Path(output_dir).resolve(strict=True)
    if not out_dir.is_dir() or not _within(out_dir, artifact_root):
        raise ProvenanceError("output directory must already exist inside the permitted artifacts directory")
    record, _ = _load_json(record_file, "build record")
    manifest, manifest_bytes = _load_json(manifest_file, "source manifest")
    _validate_manifest(manifest)
    _validate_record(record)
    manifest_digest = sha256_bytes(manifest_bytes)
    if record["source_manifest_sha256"] != manifest_digest:
        raise ProvenanceError("source manifest digest differs from build record")
    snapshot = manifest["source_snapshot"]
    if record["source_commit"] != snapshot["git_head_commit"]:
        raise ProvenanceError("build-record source commit differs from source manifest")
    expected_revision = f"worktree-snapshot-{snapshot['git_head_commit'][:12]}-plus-{sum(1 for x in manifest['build_inputs'] if x['git_status'] == 'untracked')}untracked"
    if record["source_revision"] != expected_revision:
        raise ProvenanceError("build-record source revision differs from manifest snapshot metadata")
    base = manifest["base_image"]
    if record["base_image_digest"] != base["manifest_list_digest"] or record["base_image_ref"] != base["tag"] + "@" + base["manifest_list_digest"]:
        raise ProvenanceError("build-record base-image reference/digest differs from source manifest")
    lock_entry = next(x for x in manifest["build_inputs"] if x["path"] == "backend/requirements-recovery.lock")
    if record["lockfile_sha256"] != lock_entry["sha256"]:
        raise ProvenanceError("build-record lockfile digest differs from source manifest")
    verified_files = []
    for entry in manifest["build_inputs"]:
        source = safe_relative_file(root, entry["path"], "source manifest path")
        actual = sha256_file(source)
        if actual != entry["sha256"] or source.stat().st_size != entry["bytes"]:
            raise ProvenanceError(f"source input hash/size mismatch: {entry['path']}")
        verified_files.append({"path": entry["path"], "sha256": "sha256:" + actual})
    git = _git_facts(root, snapshot["git_head_commit"], manifest["build_inputs"])
    if (git["branch"] != snapshot["git_branch"] or git["commitMessage"] != snapshot["git_head_message"] or
            git["commitDate"] != snapshot["git_head_date"]):
        raise ProvenanceError("source-manifest Git branch/message/date differs from actual repository state")
    artifact_by_platform = {a["platform"]: a for a in record["artifacts"]}
    artifacts, subjects = [], []
    for platform in sorted(EXPECTED_PLATFORMS):
        item = artifact_by_platform[platform]
        arch = platform.split("/")[1]
        expected_name = re.compile(rf"^quotivus-recovery-{re.escape(arch)}-[0-9]{{12}}\.tar$")
        if not isinstance(item["file"], str) or not expected_name.fullmatch(item["file"]):
            raise ProvenanceError(f"invalid artifact filename for {platform}")
        archive = safe_relative_file(artifact_root, item["file"], "artifact path")
        archive_bytes = archive.read_bytes()
        archive_digest = sha256_bytes(archive_bytes)
        if archive_digest != item["sha256"] or len(archive_bytes) != item["bytes"]:
            raise ProvenanceError(f"artifact archive digest/size differs from build record: {archive.name}")
        oci = inspect_oci_archive(archive_bytes, platform)
        if oci["nestedIndexDigest"] != item["manifest_list_digest"]:
            raise ProvenanceError(f"OCI nested index digest differs from build record: {platform}")
        if oci["imageManifestDigest"] != item["image_manifest_digest"]:
            raise ProvenanceError(f"OCI image manifest digest differs from build record: {platform}")
        if oci["attestationManifestDigest"] != item["attestation_manifest_digest"] or item["attestation_manifests"] != 1:
            raise ProvenanceError(f"OCI attestation digest/count differs from build record: {platform}")
        artifacts.append({"platform": platform, "archiveName": archive.name,
                          "archiveSha256": "sha256:" + archive_digest,
                          "imageManifestDigest": oci["imageManifestDigest"]})
        subjects.append({"name": archive.name, "digest": {"sha256": archive_digest}})
    if len({s["name"] for s in subjects}) != len(subjects):
        raise ProvenanceError("duplicate artifact subject names")
    now = utc_now().replace(microsecond=0).isoformat().replace("+00:00", "Z")
    predicate = {
        "buildType": BUILD_TYPE,
        "invocation": {"mode": "local-operator-invoked", "startedOn": record["build_date"], "finishedOn": now, "command": command},
        "environment": {"description": "Local operator workstation using Docker Desktop and its BuildKit builder; not an independently trusted build platform.",
                        "dockerDesktopVersion": None, "dockerVersion": tool_version("docker", "--version"),
                        "buildxVersion": tool_version("docker", "buildx", "version"), "buildkitVersion": None},
        "source": {"gitCommit": snapshot["git_head_commit"], "snapshotDescription": snapshot["note"],
                   "manifestSha256": "sha256:" + manifest_digest, "manifestFiles": verified_files, "gitVerification": git},
        "dependencies": {"lockfileSha256": "sha256:" + record["lockfile_sha256"],
                         "baseImageReference": record["base_image_ref"],
                         "baseImageManifestListDigest": record["base_image_digest"],
                         "baseImagePlatformDigests": base["platform_digests"]},
        "artifacts": artifacts,
        "assertions": {"status": "self-asserted", "recordedValues": ["snapshot description", "operator command", "local environment version availability"],
                       "locallyVerifiedValues": ["source manifest digest", "source input digests and sizes", "Git HEAD and status", "archive digests and sizes", "OCI index/blob/manifest/config relationships and platform", "record-to-manifest consistency"],
                       "trustedPlatformVerification": "not-independently-generated-or-verified-by-a-trusted-build-platform",
                       "slsaConformance": "none-claimed"}}
    statement = {"_type": STATEMENT_TYPE, "subject": subjects, "predicateType": PREDICATE_TYPE, "predicate": predicate}
    errors = validate_statement(statement, schema_path)
    if errors:
        raise ProvenanceError("generated Statement failed validation: " + "; ".join(errors))
    name = "local-build-provenance-" + utc_now().strftime("%Y%m%dT%H%M%SZ") + ".json"
    out = out_dir / name
    _atomic_create(out, (json.dumps(statement, indent=2) + "\n").encode("utf-8"))
    return out


def tool_version(*args):
    try:
        result = subprocess.run(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
        return result.stdout.strip().splitlines()[0] if result.returncode == 0 and result.stdout.strip() else None
    except OSError:
        return None


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    gen = sub.add_parser("generate")
    gen.add_argument("--record", required=True)
    gen.add_argument("--manifest", required=True)
    gen.add_argument("--output-dir", required=True)
    gen.add_argument("--command", default="docker buildx build (local operator invocation)")
    val = sub.add_parser("validate")
    val.add_argument("statement")
    args = parser.parse_args()
    try:
        if args.action == "generate":
            print(generate(args.record, args.manifest, args.output_dir, args.command))
        else:
            statement_path = safe_absolute_file(args.statement, ARTIFACTS, "Statement")
            statement, _ = _load_json(statement_path, "Statement")
            errors = validate_statement(statement)
            if errors:
                raise ProvenanceError("\n".join(errors))
            print("valid")
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
