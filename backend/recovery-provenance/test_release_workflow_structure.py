import hashlib
import json
import pathlib
import re
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE = WORKFLOWS / "release-images.yml"
SHA_PIN = re.compile(r"^[0-9a-f]{40}$")
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


def load_yaml(path):
    # BaseLoader keeps `on` a string, as GitHub Actions expects.
    return yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def registry_digest(raw_manifest):
    """Registry digest is SHA-256 over the exact raw manifest response bytes."""
    return "sha256:" + hashlib.sha256(raw_manifest).hexdigest()


class WorkflowStructureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.release = load_yaml(RELEASE)
        cls.ci = load_yaml(WORKFLOWS / "ci.yml")

    def test_yaml_parses_and_tag_ref_gate_fails_closed(self):
        self.assertIn("on", self.release)
        self.assertEqual(self.release["on"], {"push": {"tags": ["v*.*.*"]}})
        self.assertEqual(list(self.ci["on"]), ["push", "pull_request"])
        gate = self.release["jobs"]["release-gate"]["steps"][0]
        self.assertEqual(gate["env"]["RELEASE_ENABLED"], "${{ vars.QUOTIVUS_RELEASE_ENABLED }}")
        run = gate["run"]
        self.assertRegex(run, r'RELEASE_ENABLED.*!= "true"')
        self.assertIn('GITHUB_REF" != "refs/tags/$RELEASE_REF"', run)
        self.assertIn(r"^v[0-9]+\.[0-9]+\.[0-9]+$", run)

    def test_all_external_actions_are_full_sha_pinned(self):
        for path in WORKFLOWS.glob("*.yml"):
            workflow = load_yaml(path)
            for job_name, job in workflow["jobs"].items():
                for step in job.get("steps", []):
                    reference = step.get("uses")
                    if reference and not reference.startswith("./"):
                        self.assertRegex(reference.rsplit("@", 1)[-1], SHA_PIN,
                                         f"{path.name}:{job_name}: {reference}")

    def test_job_permissions_and_dependencies(self):
        jobs = self.release["jobs"]
        self.assertEqual(self.release["permissions"], {"contents": "read"})
        self.assertEqual(jobs["build"]["permissions"], {"contents": "read"})
        self.assertEqual(jobs["publish"]["permissions"], {"contents": "read", "packages": "write"})
        self.assertEqual(jobs["attest"]["permissions"], {
            "contents": "read", "packages": "write", "id-token": "write", "attestations": "write"})
        self.assertEqual(jobs["verify"]["permissions"], {
            "contents": "read", "packages": "read", "attestations": "read"})
        self.assertEqual(jobs["publish"]["needs"], ["release-gate", "build"])
        self.assertEqual(jobs["attest"]["needs"], "publish")
        self.assertEqual(jobs["verify"]["needs"], ["publish", "attest"])
        self.assertEqual(jobs["publish"]["environment"], "quotivus-container-release")

    def test_build_matrix_contexts_and_architectures(self):
        matrix = self.release["jobs"]["build"]["strategy"]["matrix"]["include"]
        actual = {(row["component"], row["platform"], row["dockerfile"], row["artifact"])
                  for row in matrix}
        self.assertEqual(actual, {
            ("backend", "linux/amd64", "backend/Dockerfile", "backend-amd64"),
            ("backend", "linux/arm64", "backend/Dockerfile", "backend-arm64"),
            ("frontend", "linux/amd64", "frontend/Dockerfile.prod", "frontend-amd64"),
            ("frontend", "linux/arm64", "frontend/Dockerfile.prod", "frontend-arm64"),
            ("recovery", "linux/amd64", "backend/Dockerfile.recovery", "recovery-amd64"),
            ("recovery", "linux/arm64", "backend/Dockerfile.recovery", "recovery-arm64"),
            ("migrations", "linux/arm64", "backend/Dockerfile.migrations", "migrations-arm64"),
        })
        self.assertTrue(any("setup-qemu-action@" in s.get("uses", "")
                            for s in self.release["jobs"]["build"]["steps"]))
        for s in self.release["jobs"]["build"]["steps"]:
            if "docker/build-push-action@" in s.get("uses", ""):
                self.assertIn(s["with"]["context"], {"backend", "${{ matrix.context }}"})
                self.assertEqual(s["with"]["push"], "false")

    def test_registry_digests_are_raw_manifest_hashes_and_used_consistently(self):
        jobs = self.release["jobs"]
        publish_run = next(s["run"] for s in jobs["publish"]["steps"] if s.get("id") == "publish")
        self.assertIn('imagetools inspect "$reference" --raw | sha256sum', publish_run)
        self.assertNotIn(".Manifest.Digest", publish_run)
        for output in (
            "recovery_amd64_digest", "recovery_arm64_digest", "recovery_index_digest",
            "migration_digest", "backend_amd64_digest", "backend_arm64_digest",
            "backend_index_digest", "frontend_amd64_digest", "frontend_arm64_digest",
            "frontend_index_digest",
        ):
            self.assertIn(f"{output}=$(manifest_digest", publish_run)
            self.assertIn(f"steps.publish.outputs.{output}", str(jobs["publish"]["outputs"]))
        verify_run = "\n".join(s.get("run", "") for s in jobs["verify"]["steps"])
        self.assertIn('imagetools inspect "${image}@${expected}" --raw | sha256sum', verify_run)
        self.assertIn('verify_index recovery "$RECOVERY_IMAGE" "$RECOVERY_INDEX_DIGEST"', verify_run)
        self.assertIn('verify_digest "$MIGRATION_IMAGE" "$MIGRATION_DIGEST"', verify_run)
        self.assertIn('verify_provenance "$RECOVERY_IMAGE" "$RECOVERY_INDEX_DIGEST"', verify_run)

    def test_index_descriptor_digests_bind_platforms(self):
        # Exercise the exact digest rule on representative OCI index bytes and
        # require the verifier to compare each descriptor digest to published
        # per-platform digests, not just count platform names.
        index = {"schemaVersion": 2, "manifests": [
            {"digest": "sha256:" + "a" * 64, "platform": {"os": "linux", "architecture": "amd64"}},
            {"digest": "sha256:" + "b" * 64, "platform": {"os": "linux", "architecture": "arm64"}},
        ]}
        raw = json.dumps(index, separators=(",", ":")).encode()
        self.assertEqual(registry_digest(raw), "sha256:" + hashlib.sha256(raw).hexdigest())
        parsed = json.loads(raw)
        self.assertEqual({m["platform"]["architecture"]: m["digest"] for m in parsed["manifests"]},
                         {"amd64": "sha256:" + "a" * 64, "arm64": "sha256:" + "b" * 64})
        verify = "\n".join(s.get("run", "") for s in self.release["jobs"]["verify"]["steps"])
        self.assertIn("RECOVERY_AMD64_DIGEST", verify)
        self.assertIn("RECOVERY_ARM64_DIGEST", verify)
        self.assertIn("index descriptors do not match published platform manifests", verify)
        self.assertIn(
            'verify_index recovery "$RECOVERY_IMAGE" "$RECOVERY_INDEX_DIGEST" '
            '"$RECOVERY_AMD64_DIGEST" "$RECOVERY_ARM64_DIGEST"', verify
        )

    def test_sbom_attestation_and_exact_verification_identity(self):
        attest = self.release["jobs"]["attest"]["steps"]
        sboms = [s for s in attest if "anchore/sbom-action@" in s.get("uses", "")]
        attestations = [s for s in attest if "actions/attest@" in s.get("uses", "")]
        self.assertEqual(len(sboms), 7)
        self.assertEqual(len(attestations), 17)
        for step in sboms:
            self.assertEqual(step["with"]["format"], "spdx-json")
        for step in attestations:
            self.assertEqual(step["with"]["push-to-registry"], "true")
        run = "\n".join(s.get("run", "") for s in self.release["jobs"]["verify"]["steps"])
        for flag, value in (("--repo", '"$GITHUB_REPOSITORY"'),
                            ("--signer-workflow", '"$GITHUB_REPOSITORY/.github/workflows/release-images.yml"'),
                            ("--cert-oidc-issuer", "https://token.actions.githubusercontent.com")):
            self.assertIn(flag + " " + value, run)
        self.assertIn("https://spdx.dev/Document/v2.3", run)
        self.assertIn("https://slsa.dev/provenance/v1", run)

    def test_verified_manifest_is_retained_and_attached_only_after_verification(self):
        jobs = self.release["jobs"]
        verify = jobs["verify"]
        upload_artifact = next(
            step for step in verify["steps"]
            if step.get("uses", "").startswith("actions/upload-artifact@")
            and step.get("with", {}).get("name", "").startswith("release-image-manifest-")
        )
        self.assertEqual(upload_artifact["with"]["retention-days"], "90")
        release = jobs["release"]
        self.assertEqual(release["needs"], ["verify"])
        self.assertEqual(release["permissions"]["contents"], "write")
        download = next(
            step for step in release["steps"]
            if step.get("uses", "").startswith("actions/download-artifact@")
        )
        self.assertEqual(download["with"]["name"], upload_artifact["with"]["name"])
        attach = next(step for step in release["steps"] if "gh release" in step.get("run", ""))
        self.assertIn("gh release upload", attach["run"])
        self.assertIn("gh release create", attach["run"])
        self.assertIn("--verify-tag", attach["run"])
        verify_steps = verify["steps"]
        manifest_step = next(i for i, step in enumerate(verify_steps)
                             if "release-images.json" in step.get("run", ""))
        upload_step = next(i for i, step in enumerate(verify_steps)
                           if step is upload_artifact)
        self.assertGreater(upload_step, manifest_step)


if __name__ == "__main__":
    unittest.main(verbosity=2)
