"""Integration and validation tests using disposable synthetic Git/OCI fixtures."""
import hashlib
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import local_build_provenance as provenance


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def blob(data):
    digest = hashlib.sha256(data).hexdigest()
    return digest, {"mediaType": "application/octet-stream", "digest": "sha256:" + digest, "size": len(data)}


def make_oci(path, platform):
    os_name, arch = platform.split("/")
    blobs = {}
    config_data = encoded({"os": os_name, "architecture": arch})
    config_digest, config_desc = blob(config_data); config_desc["mediaType"] = provenance.OCI_CONFIG; blobs[config_digest] = config_data
    layer_data = b"synthetic-image-layer"
    layer_digest, layer_desc = blob(layer_data); layer_desc["mediaType"] = "application/vnd.oci.image.layer.v1.tar+gzip"; blobs[layer_digest] = layer_data
    image = {"schemaVersion": 2, "mediaType": provenance.OCI_MANIFEST, "config": config_desc, "layers": [layer_desc]}
    image_data = encoded(image); image_digest, _ = blob(image_data); blobs[image_digest] = image_data
    empty_data = b"{}"; empty_digest, empty_desc = blob(empty_data); empty_desc["mediaType"] = "application/vnd.oci.empty.v1+json"; blobs[empty_digest] = empty_data
    att_layer_data = b"synthetic-attestation"
    att_layer_digest, att_layer_desc = blob(att_layer_data); att_layer_desc["mediaType"] = "application/vnd.in-toto+json"; blobs[att_layer_digest] = att_layer_data
    att = {"schemaVersion": 2, "mediaType": provenance.OCI_MANIFEST, "artifactType": provenance.OCI_ATTESTATION,
           "config": empty_desc, "layers": [att_layer_desc],
           "subject": {"mediaType": provenance.OCI_MANIFEST, "digest": "sha256:" + image_digest, "size": len(image_data)}}
    att_data = encoded(att); att_digest, _ = blob(att_data); blobs[att_digest] = att_data
    image_descriptor = {"mediaType": provenance.OCI_MANIFEST, "digest": "sha256:" + image_digest,
                        "size": len(image_data), "platform": {"os": os_name, "architecture": arch}}
    att_descriptor = {"mediaType": provenance.OCI_MANIFEST, "digest": "sha256:" + att_digest,
                      "size": len(att_data), "platform": {"os": "unknown", "architecture": "unknown"},
                      "annotations": {"vnd.docker.reference.type": "attestation-manifest",
                                      "vnd.docker.reference.digest": "sha256:" + image_digest}}
    nested = {"schemaVersion": 2, "mediaType": provenance.OCI_INDEX, "manifests": [image_descriptor, att_descriptor]}
    nested_data = encoded(nested); nested_digest, _ = blob(nested_data); blobs[nested_digest] = nested_data
    top = {"schemaVersion": 2, "mediaType": provenance.OCI_INDEX, "manifests": [{
        "mediaType": provenance.OCI_INDEX, "digest": "sha256:" + nested_digest, "size": len(nested_data)}]}
    with tarfile.open(path, "w") as archive:
        for name, data in [("oci-layout", encoded({"imageLayoutVersion": "1.0.0"})), ("index.json", encoded(top))] + [(f"blobs/sha256/{key}", val) for key, val in sorted(blobs.items())]:
            info = tarfile.TarInfo(name); info.size = len(data); info.mode = 0o644
            import io
            archive.addfile(info, io.BytesIO(data))
    return {"nestedIndexDigest": "sha256:" + nested_digest, "imageManifestDigest": "sha256:" + image_digest,
            "attestationManifestDigest": "sha256:" + att_digest}


class GeneratorFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="quotivus-provenance-test-")
        self.root = Path(self.temp.name) / "repo"
        self.prov = self.root / "backend" / "recovery-provenance"
        self.artifacts = self.prov / "artifacts"
        self.artifacts.mkdir(parents=True)
        self.manifest_path = self.prov / "source-manifest.json"
        self.input_values = {}
        for rel in sorted(provenance.EXPECTED_INPUTS):
            target = self.root / rel; target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(("fixture:" + rel).encode()); self.input_values[rel] = target.read_bytes()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        untracked_paths = {"backend/Dockerfile.recovery", "backend/Dockerfile.recovery.dockerignore",
                           "backend/requirements-recovery.in", "backend/requirements-recovery.lock", "backend/recovery.py"}
        tracked = [p for p in sorted(provenance.EXPECTED_INPUTS) if p not in untracked_paths]
        subprocess.run(["git", "-C", str(self.root), "add", "--", *tracked], check=True)
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture"], check=True)
        commit = subprocess.run(["git", "-C", str(self.root), "rev-parse", "HEAD"], check=True, stdout=subprocess.PIPE, text=True).stdout.strip()
        branch = subprocess.run(["git", "-C", str(self.root), "branch", "--show-current"], check=True, stdout=subprocess.PIPE, text=True).stdout.strip()
        message = subprocess.run(["git", "-C", str(self.root), "log", "-1", "--format=%s"], check=True, stdout=subprocess.PIPE, text=True).stdout.strip()
        commit_date = subprocess.run(["git", "-C", str(self.root), "log", "-1", "--format=%cI"], check=True, stdout=subprocess.PIPE, text=True).stdout.strip()
        statuses = {p: ("untracked" if p in untracked_paths else "tracked-clean") for p in sorted(provenance.EXPECTED_INPUTS)}
        inputs = [{"path": p, "sha256": hashlib.sha256(self.input_values[p]).hexdigest(), "bytes": len(self.input_values[p]),
                   "git_status": statuses[p], "role": "fixture"} for p in sorted(provenance.EXPECTED_INPUTS)]
        self.manifest = {
            "_comment": "fixture", "_generated": "2026-12-18", "_generator": "test",
            "source_snapshot": {"git_branch": branch, "git_head_commit": commit, "git_head_message": message,
                                "git_head_date": commit_date, "working_tree_state": "dirty", "note": "temporary source snapshot"},
            "base_image": {"tag": "python:fixture", "registry": "docker.io/library/python",
                            "manifest_list_digest": "sha256:" + "b" * 64,
                            "platform_digests": {"linux/amd64": "sha256:" + "c" * 64, "linux/arm64/v8": "sha256:" + "d" * 64},
                            "python_version": "3.14", "python_source_sha256": "e" * 64, "base_os": "fixture",
                            "upstream_source": "https://example.invalid/src", "verification_method": "fixture"},
            "build_inputs": inputs,
            "summary": {"total_files": 18, "untracked_files": 5, "tracked_clean_files": 13,
                        "tracked_modified_files": 0, "lockfile_packages": 1, "lockfile_hashes": 1,
                        "require_hashes_enforced": True}}
        self.write_manifest()
        self.record = {"build_date": "2026-12-18T16:05:37Z", "source_commit": commit,
                       "source_revision": "worktree-snapshot-" + commit[:12] + "-plus-5untracked",
                       "source_manifest_sha256": hashlib.sha256(self.manifest_path.read_bytes()).hexdigest(),
                       "base_image_ref": "python:fixture@sha256:" + "b" * 64,
                       "base_image_digest": "sha256:" + "b" * 64,
                       "lockfile_sha256": next(x["sha256"] for x in inputs if x["path"] == "backend/requirements-recovery.lock"), "artifacts": []}
        for platform in sorted(provenance.EXPECTED_PLATFORMS):
            arch = platform.split("/")[1]; filename = f"quotivus-recovery-{arch}-202612181705.tar"
            path = self.artifacts / filename
            oci = make_oci(path, platform)
            self.record["artifacts"].append({"platform": platform, "file": filename,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "bytes": path.stat().st_size,
                "manifest_list_digest": oci["nestedIndexDigest"], "image_manifest_digest": oci["imageManifestDigest"],
                "attestation_manifest_digest": oci["attestationManifestDigest"], "attestation_manifests": 1})
        self.record_path = self.artifacts / "build-record-202612181705.json"
        self.write_record()

    def tearDown(self):
        self.temp.cleanup()

    def write_manifest(self):
        self.manifest_path.write_text(json.dumps(self.manifest, indent=2) + "\n", encoding="utf-8")

    def write_record(self):
        self.record_path.write_text(json.dumps(self.record, indent=2) + "\n", encoding="utf-8")

    def generate(self):
        with mock.patch.object(provenance, "tool_version", return_value=None):
            return provenance.generate(self.record_path, self.manifest_path, self.artifacts, "fixture build",
                repository_root=self.root, artifacts_root=self.artifacts, schema_path=provenance.SCHEMA_PATH)

    def outputs(self):
        return list(self.artifacts.glob("local-build-provenance-*.json"))

    def test_generates_statement_from_verified_oci_contents(self):
        out = self.generate()
        statement = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual([], provenance.validate_statement(statement))
        self.assertEqual(provenance.EXPECTED_PLATFORMS, {x["platform"] for x in statement["predicate"]["artifacts"]})
        for subject, artifact in zip(statement["subject"], statement["predicate"]["artifacts"]):
            self.assertEqual(subject["name"], artifact["archiveName"])
            self.assertEqual(subject["digest"]["sha256"], artifact["archiveSha256"].split(":", 1)[1])
        self.assertEqual(self.record["source_commit"], statement["predicate"]["source"]["gitVerification"]["headCommit"])

    def test_generates_from_timestamped_release_manifest_without_historical_default(self):
        historical_bytes = self.manifest_path.read_bytes()
        release_manifest = self.prov / "source-manifest-release-20261219T120000Z.json"
        release_manifest.write_bytes(historical_bytes)
        self.manifest_path.unlink()
        self.record["source_manifest_sha256"] = hashlib.sha256(historical_bytes).hexdigest()
        self.write_record()
        with mock.patch.object(provenance, "tool_version", return_value=None):
            out = provenance.generate(
                self.record_path,
                release_manifest,
                self.artifacts,
                "fixture build using release manifest",
                repository_root=self.root,
                artifacts_root=self.artifacts,
                schema_path=provenance.SCHEMA_PATH,
            )
        statement = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual([], provenance.validate_statement(statement))
        self.assertFalse(self.manifest_path.exists())

    def test_duplicate_subjects_are_rejected_by_statement_validator(self):
        out = self.generate()
        statement = json.loads(out.read_text(encoding="utf-8"))
        statement["subject"].append(dict(statement["subject"][0]))
        self.assertTrue(any("duplicate subject" in error or "one-to-one" in error
                            for error in provenance.validate_statement(statement)))

    def test_invalid_rfc3339_datetime_in_generated_statement_is_rejected(self):
        out = self.generate()
        statement = json.loads(out.read_text(encoding="utf-8"))
        statement["predicate"]["invocation"]["startedOn"] = "2026-12-18T16:05:37"
        self.assertTrue(any("date-time" in error for error in provenance.validate_statement(statement)))

    def test_source_file_tampering_fails_without_statement(self):
        for path in ("backend/auth.py", "backend/requirements-recovery.lock"):
            target = self.root / path; original = target.read_bytes()
            target.write_bytes(b"tampered")
            with self.assertRaises(provenance.ProvenanceError): self.generate()
            target.write_bytes(original)
        self.assertEqual([], self.outputs())

    def test_archive_tampering_fails_without_statement(self):
        artifact = self.artifacts / self.record["artifacts"][0]["file"]
        artifact.write_bytes(artifact.read_bytes() + b"tamper")
        with self.assertRaises(provenance.ProvenanceError): self.generate()
        self.assertEqual([], self.outputs())

    def test_absolute_traversal_and_symlink_paths_fail_closed(self):
        original = self.manifest["build_inputs"][0]["path"]
        for bad in (str((self.root / original).resolve()), "../outside"):
            self.manifest["build_inputs"][0]["path"] = bad; self.write_manifest()
            with self.assertRaises(provenance.ProvenanceError): self.generate()
        self.manifest["build_inputs"][0]["path"] = original; self.write_manifest()
        target_dir = self.root / "backend" / "routers"
        saved_dir = self.root / "backend" / "routers-saved"
        outside = Path(self.temp.name) / "outside-routers"
        outside.mkdir()
        target_dir.replace(saved_dir)
        try:
            result = subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(target_dir), str(outside)],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if result.returncode:
                self.skipTest("Windows directory junction unavailable: " + result.stderr.strip())
            with self.assertRaises(provenance.ProvenanceError): self.generate()
        finally:
            if target_dir.exists(): os.rmdir(target_dir)
            saved_dir.replace(target_dir)
        self.assertEqual([], self.outputs())

    def test_unexpected_and_missing_manifest_inputs_fail(self):
        original = self.manifest["build_inputs"][-1]
        self.manifest["build_inputs"] = self.manifest["build_inputs"][:-1]
        self.write_manifest()
        with self.assertRaises(provenance.ProvenanceError): self.generate()
        self.manifest["build_inputs"].append(dict(original, path="backend/unexpected.py"))
        self.write_manifest()
        with self.assertRaises(provenance.ProvenanceError): self.generate()
        self.assertEqual([], self.outputs())

    def test_duplicate_manifest_input_and_malformed_json_fail(self):
        self.manifest["build_inputs"].append(dict(self.manifest["build_inputs"][0]))
        self.write_manifest()
        with self.assertRaises(provenance.ProvenanceError): self.generate()
        self.manifest_path.write_text("{ malformed", encoding="utf-8")
        with self.assertRaises(provenance.ProvenanceError): self.generate()
        self.assertEqual([], self.outputs())

    def test_stale_manifest_digest_and_git_metadata_mismatch_fail(self):
        original = self.manifest["source_snapshot"]["note"]
        self.manifest["source_snapshot"]["note"] = original + " stale"
        self.write_manifest()
        with self.assertRaisesRegex(provenance.ProvenanceError, "manifest digest"):
            self.generate()
        self.record["source_manifest_sha256"] = hashlib.sha256(self.manifest_path.read_bytes()).hexdigest()
        self.manifest["source_snapshot"]["git_head_message"] = "stale commit message"
        self.write_manifest()
        self.record["source_manifest_sha256"] = hashlib.sha256(self.manifest_path.read_bytes()).hexdigest()
        self.write_record()
        with self.assertRaisesRegex(provenance.ProvenanceError, "Git branch/message/date"):
            self.generate()
        self.assertEqual([], self.outputs())

    def test_working_tree_status_must_match_manifest_input_status(self):
        path = "backend/main.py"
        source = self.root / path
        source.write_bytes(source.read_bytes() + b" changed")
        entry = next(x for x in self.manifest["build_inputs"] if x["path"] == path)
        entry["sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
        entry["bytes"] = source.stat().st_size
        self.write_manifest()
        self.record["source_manifest_sha256"] = hashlib.sha256(self.manifest_path.read_bytes()).hexdigest()
        self.write_record()
        with self.assertRaisesRegex(provenance.ProvenanceError, "Git status is stale"):
            self.generate()
        self.assertEqual([], self.outputs())

    def test_source_commit_lockfile_and_base_image_mismatches_fail(self):
        cases = [("source_commit", "0" * 40), ("lockfile_sha256", "0" * 64),
                 ("base_image_digest", "0" * 64), ("base_image_ref", "wrong@sha256:" + "b" * 64)]
        original = json.loads(json.dumps(self.record))
        for field, value in cases:
            self.record = json.loads(json.dumps(original)); self.record[field] = value; self.write_record()
            with self.assertRaises(provenance.ProvenanceError): self.generate()
        self.assertEqual([], self.outputs())

    def test_image_manifest_digest_is_recomputed_from_oci(self):
        self.record["artifacts"][0]["image_manifest_digest"] = "sha256:" + "f" * 64; self.write_record()
        with self.assertRaisesRegex(provenance.ProvenanceError, "image manifest digest"):
            self.generate()
        self.assertEqual([], self.outputs())

    def test_oci_platform_metadata_must_match_archive_record(self):
        item = next(x for x in self.record["artifacts"] if x["platform"] == "linux/amd64")
        archive = self.artifacts / item["file"]
        verified = make_oci(archive, "linux/arm64")
        data = archive.read_bytes(); item["sha256"] = hashlib.sha256(data).hexdigest(); item["bytes"] = len(data)
        item["manifest_list_digest"] = verified["nestedIndexDigest"]
        item["image_manifest_digest"] = verified["imageManifestDigest"]
        item["attestation_manifest_digest"] = verified["attestationManifestDigest"]
        self.write_record()
        with self.assertRaisesRegex(provenance.ProvenanceError, "platform"):
            self.generate()
        self.assertEqual([], self.outputs())

    def test_duplicate_oci_manifest_descriptor_fails(self):
        item = next(x for x in self.record["artifacts"] if x["platform"] == "linux/amd64")
        archive = self.artifacts / item["file"]
        import io
        with tarfile.open(archive, "r") as tar:
            files = {m.name: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}
        top = json.loads(files["index.json"])
        old_digest = top["manifests"][0]["digest"].split(":", 1)[1]
        nested_path = "blobs/sha256/" + old_digest
        nested = json.loads(files[nested_path]); nested["manifests"].append(dict(nested["manifests"][0]))
        nested_data = encoded(nested); new_digest = hashlib.sha256(nested_data).hexdigest()
        files.pop(nested_path)
        top["manifests"][0]["digest"] = "sha256:" + new_digest
        top["manifests"][0]["size"] = len(nested_data)
        files["blobs/sha256/" + new_digest] = nested_data
        files["index.json"] = encoded(top)
        tmp = archive.with_suffix(".tmp")
        with tarfile.open(tmp, "w") as tar:
            for name, data in files.items():
                info = tarfile.TarInfo(name); info.size = len(data); tar.addfile(info, io.BytesIO(data))
        tmp.replace(archive)
        data = archive.read_bytes(); item["sha256"] = hashlib.sha256(data).hexdigest(); item["bytes"] = len(data)
        item["manifest_list_digest"] = "sha256:" + new_digest
        self.write_record()
        with self.assertRaisesRegex(provenance.ProvenanceError, "duplicate manifest"):
            self.generate()
        self.assertEqual([], self.outputs())

    def test_malformed_build_record_json_fails_without_output(self):
        self.record_path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(provenance.ProvenanceError): self.generate()
        self.assertEqual([], self.outputs())

    def test_malformed_oci_and_broken_descriptor_relationship_fail(self):
        archive = self.artifacts / self.record["artifacts"][0]["file"]
        archive.write_bytes(b"not a tar archive")
        self.refresh_archive_record(archive)
        with self.assertRaises(provenance.ProvenanceError): self.generate()
        platform = self.record["artifacts"][0]["platform"]
        archive = self.artifacts / self.record["artifacts"][0]["file"]
        make_oci(archive, platform)
        self.refresh_archive_record(archive)
        # Rewrite index.json while retaining a syntactically valid tar, with a bad nested digest.
        entries = []
        with tarfile.open(archive, "r") as tar:
            entries = [(m.name, tar.extractfile(m).read()) for m in tar.getmembers() if m.isfile()]
        top = json.loads(next(data for name, data in entries if name == "index.json"))
        top["manifests"][0]["digest"] = "sha256:" + "0" * 64
        import io
        tmp = archive.with_suffix(".tmp")
        with tarfile.open(tmp, "w") as tar:
            for name, data in entries:
                if name == "index.json": data = encoded(top)
                info = tarfile.TarInfo(name); info.size = len(data); tar.addfile(info, io.BytesIO(data))
        tmp.replace(archive); self.refresh_archive_record(archive)
        with self.assertRaises(provenance.ProvenanceError): self.generate()
        self.assertEqual([], self.outputs())

    def refresh_archive_record(self, path):
        item = next(x for x in self.record["artifacts"] if x["file"] == path.name)
        data = path.read_bytes(); item["sha256"] = hashlib.sha256(data).hexdigest(); item["bytes"] = len(data); self.write_record()

    def test_duplicate_platform_and_missing_platform_fail(self):
        original = [dict(x) for x in self.record["artifacts"]]
        self.record["artifacts"][1]["platform"] = self.record["artifacts"][0]["platform"]
        self.write_record()
        with self.assertRaises(provenance.ProvenanceError): self.generate()
        self.record["artifacts"] = original[:1]; self.write_record()
        with self.assertRaises(provenance.ProvenanceError): self.generate()
        self.assertEqual([], self.outputs())

    def test_artifact_path_outside_permitted_directory_fails(self):
        self.record["artifacts"][0]["file"] = "../outside.tar"; self.write_record()
        with self.assertRaises(provenance.ProvenanceError): self.generate()
        self.assertEqual([], self.outputs())

    def test_existing_output_collision_is_not_overwritten(self):
        out = self.artifacts / "local-build-provenance-20261218T000000Z.json"
        out.write_bytes(b"preserve")
        fixed = datetime(2026, 12, 18, tzinfo=timezone.utc)
        with mock.patch.object(provenance, "utc_now", return_value=fixed), mock.patch.object(provenance, "tool_version", return_value=None):
            with self.assertRaises(FileExistsError): self.generate()
        self.assertEqual(b"preserve", out.read_bytes())

    def test_interrupted_output_write_leaves_no_final_or_temp_file(self):
        original_write = os.write; calls = 0
        def partial_then_fail(fd, data):
            nonlocal calls
            calls += 1
            if calls == 1: return original_write(fd, data[:8])
            raise OSError("simulated disk interruption")
        fixed = datetime(2026, 12, 18, tzinfo=timezone.utc)
        with mock.patch.object(provenance, "utc_now", return_value=fixed), mock.patch.object(provenance, "tool_version", return_value=None), mock.patch.object(provenance.os, "write", side_effect=partial_then_fail):
            with self.assertRaises(OSError): self.generate()
        self.assertEqual([], self.outputs())
        self.assertEqual([], list(self.artifacts.glob(".local-build-provenance-*.tmp")))


class StatementValidationTests(unittest.TestCase):
    def valid_statement(self):
        sha = "a" * 64
        predicate = {"buildType": provenance.BUILD_TYPE,
            "invocation": {"mode": "local-operator-invoked", "startedOn": "2026-12-18T16:05:37Z", "finishedOn": "2026-12-18T16:06:00Z", "command": "docker buildx build"},
            "environment": {"description": "Local operator workstation using Docker Desktop and its BuildKit builder; not an independently trusted build platform.", "dockerDesktopVersion": None, "dockerVersion": None, "buildxVersion": None, "buildkitVersion": None},
            "source": {"gitCommit": sha[:40], "snapshotDescription": "fixture", "manifestSha256": "sha256:" + sha,
                       "manifestFiles": [{"path": "backend/example", "sha256": "sha256:" + sha}],
                       "gitVerification": {"headCommit": sha[:40], "branch": "fixture", "commitMessage": "fixture", "commitDate": "2026-12-18T16:05:37Z", "workingTreeClean": True, "statusPorcelainSha256": "sha256:" + sha, "statusEntryCount": 0}},
            "dependencies": {"lockfileSha256": "sha256:" + sha, "baseImageReference": "python@sha256:" + sha,
                             "baseImageManifestListDigest": "sha256:" + sha,
                             "baseImagePlatformDigests": {"linux/amd64": "sha256:" + sha, "linux/arm64/v8": "sha256:" + sha}},
            "artifacts": [{"platform": "linux/amd64", "archiveName": "amd64.tar", "archiveSha256": "sha256:" + sha, "imageManifestDigest": "sha256:" + sha},
                          {"platform": "linux/arm64", "archiveName": "arm64.tar", "archiveSha256": "sha256:" + sha, "imageManifestDigest": "sha256:" + sha}],
            "assertions": {"status": "self-asserted", "recordedValues": ["inputs"], "locallyVerifiedValues": ["digests"],
                           "trustedPlatformVerification": "not-independently-generated-or-verified-by-a-trusted-build-platform", "slsaConformance": "none-claimed"}}
        return {"_type": provenance.STATEMENT_TYPE,
                "subject": [{"name": "amd64.tar", "digest": {"sha256": sha}}, {"name": "arm64.tar", "digest": {"sha256": sha}}],
                "predicateType": provenance.PREDICATE_TYPE, "predicate": predicate}

    def test_valid_custom_statement_passes_schema(self):
        self.assertEqual([], provenance.validate_statement(self.valid_statement()))

    def test_required_self_assertion_verification_and_slsa_guards(self):
        for field, value in (("status", "trusted"), ("trustedPlatformVerification", "verified"), ("slsaConformance", "SLSA Build L2")):
            statement = self.valid_statement(); statement["predicate"]["assertions"][field] = value
            self.assertTrue(provenance.validate_statement(statement), field)
        statement = self.valid_statement(); statement["predicate"]["runDetails"] = {"builder": {"id": "https://example.invalid"}}
        self.assertTrue(provenance.validate_statement(statement))

    def test_wrong_predicate_type_and_digest_format_are_rejected(self):
        statement = self.valid_statement(); statement["predicateType"] = "https://slsa.dev/provenance/v1"
        self.assertTrue(provenance.validate_statement(statement))
        statement = self.valid_statement(); statement["predicate"]["dependencies"]["lockfileSha256"] = "sha256:xyz"
        self.assertTrue(provenance.validate_statement(statement))

    def test_missing_required_custom_field_is_rejected(self):
        statement = self.valid_statement(); del statement["predicate"]["source"]["gitVerification"]
        self.assertTrue(provenance.validate_statement(statement))

    def test_bad_datetime_and_malformed_envelope_are_rejected(self):
        statement = {"_type": provenance.STATEMENT_TYPE, "subject": [],
                     "predicateType": provenance.PREDICATE_TYPE, "predicate": {}}
        self.assertFalse(provenance._strict_datetime("2026-12-18T16:05:37"))
        self.assertFalse(provenance._strict_datetime("not-a-date"))
        self.assertTrue(provenance.validate_statement(statement))

    def test_invalid_rfc3339_datetime_in_valid_statement_is_rejected(self):
        # A generated statement fixture is exercised in GeneratorFixture; this
        # directly verifies the strict format checker rejects naive values.
        self.assertFalse(provenance._strict_datetime("2026-12-18T16:05:37"))
        self.assertFalse(provenance._strict_datetime("2026-02-30T16:05:37Z"))

    def test_invalid_datetime_and_malformed_envelope_are_rejected(self):
        statement = {"_type": provenance.STATEMENT_TYPE, "subject": [],
                     "predicateType": provenance.PREDICATE_TYPE, "predicate": {"runDetails": {"builder": {"id": "https://example.invalid"}}}}
        self.assertTrue(provenance.validate_statement(statement))


if __name__ == "__main__":
    unittest.main(verbosity=2)
