"""Exercise the producer on temporary copies of the actual Release packages, offline."""
import hashlib
import json
from io import BytesIO
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as xml
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
PRODUCER = runpy.run_path(str(ROOT / ".github/signing/prepare-nuget.py"))
PACKAGES = PRODUCER["PACKAGES"]
SIGNING = ROOT / ".github/signing"
BATCH = runpy.run_path(str(SIGNING / "producer_batch_guard.py"))
GUARD = BATCH["guard"]
PROFILE = json.loads((SIGNING / "producer-profile.json").read_bytes(), object_pairs_hook=GUARD.unique)
BINDING = "081beaafbe458582c9cccd702485f9a272c345f8c00a72983243e3ef22e614ad"


class Qualification(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.source = Path(work.name) / "packages"
        self.source.mkdir()
        self.target = Path(work.name) / "candidate"
        for path in packages.iterdir():
            if path.suffix.lower() == ".nupkg":
                self.assertFalse(path.is_symlink())
                shutil.copyfile(path, self.source / path.name)
        self.core = self.source / f"Incursa.Qlog.{version}.nupkg"

    def prepare(self):
        PRODUCER["prepare"](self.source, self.target, "nuget-packages", PACKAGES, 1024**3)

    def archive(self, promote=False):
        with patch.dict(os.environ, SIGNED_ONLY="true", SIGN_ONLY=str(not promote).lower(),
                        PROMOTION=str(promote).lower()):
            self.prepare()
        return self.zip_candidate()

    def zip_candidate(self):
        data = BytesIO()
        with ZipFile(data, "w") as archive:
            for path in self.target.iterdir():
                archive.write(path, path.name)
        return data.getvalue()

    def dispatch(self, requested, promote=False):
        repo = "incursa/qlog-dotnet"
        owner = 1209564068
        event = dict(repository=dict(full_name=repo, id=owner, private=False, fork=False, default_branch="main"),
                     inputs=dict(version=requested, sign_only=str(not promote).lower(),
                                 request_signed_promotion=str(promote).lower()))
        env = dict(SIGNED_ONLY="true", GITHUB_REPOSITORY=repo, GITHUB_REPOSITORY_ID=str(owner),
                   GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_RUN_ID="123", GITHUB_RUN_ATTEMPT="1",
                   GITHUB_REF="refs/heads/main", GITHUB_REF_PROTECTED="true", GITHUB_SHA=commit,
                   GITHUB_WORKFLOW_REF=f"{repo}/.github/workflows/publish-nuget-packages.yml@refs/heads/main",
                   GITHUB_WORKFLOW_SHA=commit)
        return event, env

    def check_candidate(self, data, promote=False, *, changes=None, record_changes=None, profile=PROFILE):
        event, env = self.dispatch(version, promote)
        repo, owner = event["repository"]["full_name"], event["repository"]["id"]
        digest = hashlib.sha256(data).hexdigest()
        env.update(SOURCE_ARTIFACT="456", SOURCE_DIGEST=digest)
        env.update(changes or {})
        record = dict(id=456, expired=False, name="candidate-nuget-123-1", size_in_bytes=len(data),
                      digest="sha256:" + digest, workflow_run=dict(id=123, head_sha=commit, head_branch="main",
                                                                  repository_id=owner, head_repository_id=owner))
        record.update(record_changes or {})
        endpoint = f"repos/{repo}/actions/artifacts/456"
        responses = {endpoint: json.dumps(record).encode(), endpoint + "/zip": data}
        with (patch.object(GUARD, "api", side_effect=responses.__getitem__),
              patch.dict(sys.modules, producer_guard=GUARD),
              patch.object(subprocess, "Popen", side_effect=AssertionError("Offline checks cannot spawn processes"))):
            result = BATCH["candidate"](profile, event, env)
            # Exercise the workflow entry point and the exact job outputs on valid requests.
            event_path = self.source.parent / "event.json"
            event_path.write_text(json.dumps(event), encoding="utf-8")
            output = self.source.parent / "outputs"
            script = str(SIGNING / "producer_batch_guard.py")
            with patch.dict(os.environ, env, GITHUB_EVENT_PATH=str(event_path), GITHUB_OUTPUT=str(output)), \
                    patch.object(sys, "argv", [script, "candidate"]), patch.object(sys, "path", sys.path.copy()):
                runpy.run_path(script, run_name="__main__")
            self.assertCountEqual(output.read_text(encoding="utf-8").splitlines(),
                                  [f"{key}={value}" for key, value in result.items()])
            return result

    def test_batch_policy(self):
        checksums = (SIGNING / "producer-guard.sha256").read_text(encoding="utf-8").splitlines()
        files = ("producer_guard.py", "producer_batch_guard.py", "producer-profile.json")
        self.assertCountEqual(checksums, [
            f"{hashlib.sha256((SIGNING / name).read_bytes()).hexdigest()}  .github/signing/{name}"
            for name in files])
        self.assertEqual(BATCH["digest"](PROFILE), BINDING)
        self.assertEqual(PROFILE["job"], "construct-nuget")
        self.assertEqual([p["id"] for p in PROFILE["packages"]], list(PACKAGES))
        workflow = (ROOT / PROFILE["workflow"]).read_text(encoding="utf-8")
        self.assertIn(f'[[ "$PROFILE" == "{BINDING}"', workflow)
        self.assertIn(f"needs.construct-nuget.outputs.profile == '{BINDING}'", workflow)
        self.assertIn("needs.construct-nuget.outputs.mode == 'request-signed-promotion'", workflow)
        self.assertIn("needs.construct-nuget.outputs.destination == 'public'", workflow)
        self.assertIn("needs.construct-nuget.outputs.version == inputs.version", workflow)
        self.assertIn("environment: public-nuget-publish", workflow)
        self.assertLess(workflow.index("uses: actions/attest@"), workflow.index("producer_batch_guard.py candidate"))

    def test_sign_only_handoff(self):
        data = self.archive()
        self.assertEqual(self.check_candidate(data), dict(mode="sign-only", destination="sign-only",
                                                         profile=BINDING, version=version))
        with self.assertRaisesRegex(ValueError, "destination"):
            self.check_candidate(data, promote=True)

    def test_public_handoff(self):
        data = self.archive(promote=True)
        self.assertEqual(self.check_candidate(data, promote=True),
                         dict(mode="request-signed-promotion", destination="public",
                              profile=BINDING, version=version))
        with self.assertRaisesRegex(ValueError, "destination"):
            self.check_candidate(data)

    def test_untrusted_run_or_ownership(self):
        data = self.archive()
        for key, value in (("SIGNED_ONLY", "false"), ("GITHUB_RUN_ATTEMPT", "2"),
                           ("GITHUB_REF_PROTECTED", "false"), ("GITHUB_EVENT_NAME", "push"),
                           ("GITHUB_WORKFLOW_SHA", "0" * 40), ("GITHUB_REPOSITORY_ID", "1"),
                           ("GITHUB_REF", "refs/heads/topic"), ("GITHUB_WORKFLOW_REF", "wrong")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check_candidate(data, changes={key: value})
        with self.assertRaisesRegex(ValueError, "ownership"):
            self.check_candidate(data, profile=dict(PROFILE, packages=PROFILE["packages"][:-1]))

    def test_unrelated_artifact(self):
        data = self.archive()
        for key, value in (("expired", True), ("name", "candidate-nuget-123-2"), ("id", 457),
                           ("size_in_bytes", len(data) + 1), ("digest", "sha256:" + "0" * 64)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check_candidate(data, record_changes={key: value})

    def test_replaced_package_after_construction(self):
        self.archive()
        path = self.target / self.core.name
        path.write_bytes(path.read_bytes() + b"unexpected")
        with self.assertRaisesRegex(ValueError, "package digest"):
            self.check_candidate(self.zip_candidate())

    def test_incomplete_manifest_after_construction(self):
        self.archive()
        path = self.target / "release-manifest.json"
        manifest = json.loads(path.read_bytes())
        manifest["artifacts"].pop()
        path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Incomplete batch"):
            self.check_candidate(self.zip_candidate())

    def test_complete_build(self):
        self.prepare()
        manifest = json.loads((self.target / "release-manifest.json").read_bytes())
        self.assertEqual(manifest["sourceCommitSha"], commit)
        self.assertEqual(manifest["sourceRepository"], "incursa/qlog-dotnet")
        self.assertEqual(manifest["releaseVersion"], version)
        self.assertEqual(manifest["artifactMetadata"], {})
        self.assertEqual(len(manifest["artifacts"]), 4)
        cbor = xml.parse(ROOT / "Directory.Packages.props").find(
            ".//PackageVersion[@Include='System.Formats.Cbor']").get("Version")
        for item in manifest["artifacts"]:
            identity = item["metadata"]["packageId"]
            project = ROOT / "src" / identity
            path = self.target / item["file"]
            self.assertEqual(item["sha256"], hashlib.sha256((packages / path.name).read_bytes()).hexdigest())
            with ZipFile(path) as archive:
                self.assertEqual(archive.read("icon.png"), (ROOT / "NuGet/icon.png").read_bytes())
                self.assertEqual(archive.read("README.md"), (project / "README.md").read_bytes())
                for ext in ("dll", "xml"):
                    name = f"{identity}.{ext}"
                    self.assertEqual(archive.read("lib/net10.0/" + name),
                                     (project / "bin/Release/net10.0" / name).read_bytes())
                metadata = xml.fromstring(archive.read(identity + ".nuspec")).find("{*}metadata")
                [group] = metadata.findall("{*}dependencies/{*}group")
                self.assertEqual(group.get("targetFramework"), "net10.0")
                expected = [] if identity == "Incursa.Qlog" else [("Incursa.Qlog", version)]
                if identity in ("Incursa.Qlog.Cbor", "Incursa.Qlog.Import"):
                    expected.append(("System.Formats.Cbor", cbor))
                self.assertCountEqual([(d.get("id"), d.get("version")) for d in group], expected)
                print(path.name, item["sha256"], "lib/net10.0/" + identity + ".dll")

    def promotion(self):
        event, env = self.dispatch("1.1.4", promote=True)
        env.update(PROFILE="nuget-packages", SIGN_ONLY="false", PROMOTION="true",
                   REQUESTED_VERSION="1.1.4", GITHUB_EVENT_PATH=str(self.source.parent / "dispatch.json"),
                   RUNNER_TEMP=str(self.source.parent), IDENTITIES=json.dumps(PACKAGES))
        return event, env

    def check_promotion(self, event, env, *, allowed=False):
        Path(env["GITHUB_EVENT_PATH"]).write_text(json.dumps(event), encoding="utf-8")
        script = str(SIGNING / "prepare-nuget.py")
        with (patch.dict(os.environ, env, clear=True), patch.object(sys, "argv", [script, "--check-promotion"]),
              patch.object(subprocess, "Popen", side_effect=AssertionError("No live artifact access"))):
            if allowed:
                runpy.run_path(script, run_name="__main__")
                return
            with self.assertRaises(ValueError):
                runpy.run_path(script, run_name="__main__")
            with self.assertRaises(ValueError):
                PRODUCER["main"]()

    def test_promotion_build_handoff(self):
        event, env = self.promotion()
        env["BUILD_ARTIFACT"] = "qualified-packages"
        Path(env["GITHUB_EVENT_PATH"]).write_text(json.dumps(event), encoding="utf-8")
        data = BytesIO()
        with ZipFile(data, "w") as archive:
            for path in self.source.iterdir():
                archive.write(path, path.name)
        payload = data.getvalue()
        item = dict(id=789, name=env["BUILD_ARTIFACT"], expired=False, size_in_bytes=len(payload),
                    digest="sha256:" + hashlib.sha256(payload).hexdigest(),
                    workflow_run=dict(id=123, head_sha=commit, head_branch="main",
                                      repository_id=1209564068, head_repository_id=1209564068))

        def download(command, *, stdout, check):
            self.assertEqual(command, ["gh", "api", "repos/incursa/qlog-dotnet/actions/artifacts/789/zip"])
            self.assertTrue(check)
            stdout.write(payload)

        listing = json.dumps(dict(total_count=1, artifacts=[item]))
        with (patch.dict(os.environ, env, clear=True), patch.object(subprocess, "run", side_effect=download),
              patch.object(subprocess, "check_output", return_value=listing)):
            if version != env["REQUESTED_VERSION"]:
                with self.assertRaisesRegex(ValueError, "requested version"):
                    PRODUCER["main"]()
                return
            PRODUCER["main"]()
        verdict = self.check_candidate(self.zip_candidate(), promote=True)
        self.assertEqual(verdict["destination"], "public")
        self.assertEqual(verdict["mode"], "request-signed-promotion")
        manifest = json.loads((self.target / "release-manifest.json").read_bytes())
        self.assertEqual(manifest["artifactMetadata"], {"publicationDestination": "public"})

    def test_only_pinned_signed_promotion(self):
        event, env = self.promotion()
        self.check_promotion(event, env, allowed=True)
        for key, value in (("SIGNED_ONLY", "false"), ("SIGN_ONLY", "true"), ("PROMOTION", "false"),
                           ("REQUESTED_VERSION", "1.1.5"), ("REQUESTED_VERSION", " 1.1.4"),
                           ("GITHUB_RUN_ATTEMPT", "2"), ("GITHUB_REPOSITORY", "other/repo"),
                           ("GITHUB_REPOSITORY_ID", "1"), ("GITHUB_REF", "refs/tags/v1.1.4"),
                           ("GITHUB_REF_PROTECTED", "false"), ("GITHUB_EVENT_NAME", "push"),
                           ("GITHUB_WORKFLOW_REF", "other"), ("GITHUB_WORKFLOW_SHA", "0" * 40)):
            with self.subTest(key=key, value=value):
                self.check_promotion(event, dict(env, **{key: value}))
                self.check_promotion(event, {k: v for k, v in env.items() if k != key})

    def test_reject_standalone_signing_and_other_promotion_versions(self):
        for requested, promote in (("1.1.4", False), ("1.1.3", True), ("1.1.5", True)):
            with self.subTest(requested=requested, promote=promote):
                event, env = self.promotion()
                inputs = self.dispatch(requested, promote)[0]["inputs"]
                event["inputs"] = inputs
                env.update(REQUESTED_VERSION=requested, SIGN_ONLY=inputs["sign_only"],
                           PROMOTION=inputs["request_signed_promotion"])
                self.check_promotion(event, env)

    def test_only_the_approval_job_can_emit_the_handoff(self):
        workflow = (ROOT / PROFILE["workflow"]).read_text(encoding="utf-8")
        before, approval = workflow.split("  approve-signed-promotion:", 1)
        self.assertIn("inputs.request_signed_promotion && !inputs.sign_only", before)
        self.assertIn("inputs.version == '1.1.4'", before)
        self.assertIn("--check-promotion", before)
        self.assertNotIn("--arg source_repository", before)
        self.assertIn("needs: construct-nuget", approval)
        self.assertIn("environment: public-nuget-publish", approval)
        self.assertIn("set -euo pipefail", approval)
        self.assertLess(approval.index("/approvals"), approval.index("--arg source_repository"))
        self.assertIn('length == 1 and .[0].state == "approved"', approval)

    def test_dispatch_evidence_must_match(self):
        event, env = self.promotion()
        for change in (dict(private=True), dict(fork=True), dict(default_branch="other"),
                       dict(id=1), dict(full_name="other/repo")):
            with self.subTest(change=change):
                self.check_promotion(dict(event, repository=dict(event["repository"], **change)), env)
        for key in event["inputs"]:
            with self.subTest(key=key):
                inputs = dict(event["inputs"])
                del inputs[key]
                self.check_promotion(dict(event, inputs=inputs), env)

    def test_unsigned_uploads_are_disabled(self):
        workflow = (ROOT / ".github/workflows/publish-nuget-packages.yml").read_text(encoding="utf-8")
        self.assertNotIn("NUGET_API_KEY", workflow)
        self.assertNotRegex(workflow, r"(?i)nuget\s+push")
        self.assertNotIn("secrets.", workflow)

    def test_signed_input(self):
        with ZipFile(self.core, "a") as archive:
            archive.writestr(".signature.p7s", b"existing signature")
        with self.assertRaisesRegex(ValueError, "already signed"):
            self.prepare()

    def test_incomplete_batch(self):
        self.core.unlink()
        with self.assertRaisesRegex(ValueError, "Missing payloads"):
            self.prepare()

    def test_wrong_commit(self):
        with patch.dict(os.environ, GITHUB_SHA="0" * 40):
            with self.assertRaisesRegex(ValueError, "source mismatch"):
                self.prepare()

    def test_wrong_version(self):
        with patch.dict(os.environ, REQUESTED_VERSION=version + ".1"):
            with self.assertRaisesRegex(ValueError, "requested version"):
                self.prepare()

    def test_extra_library(self):
        with ZipFile(self.core, "a") as archive:
            archive.writestr("lib/net10.0/Extra.dll", b"extra")
        with self.assertRaisesRegex(ValueError, "layout"):
            self.prepare()

    def test_wrong_icon(self):
        with ZipFile(self.core) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
        entries["icon.png"] = b"other artwork"
        with ZipFile(self.core, "w") as archive:
            for name, data in entries.items():
                archive.writestr(name, data)
        with self.assertRaisesRegex(ValueError, "Rio icon"):
            self.prepare()


if __name__ == "__main__":
    packages = Path(sys.argv[1])
    version = sys.argv[2] if len(sys.argv) > 2 else xml.parse(ROOT / "Directory.Build.props").findtext(".//Version")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    with patch.dict(os.environ, clear=True, GITHUB_SHA=commit, GITHUB_REPOSITORY="incursa/qlog-dotnet",
                    REQUESTED_VERSION=version, SIGN_ONLY="true", PROMOTION="false"):
        unittest.main(argv=sys.argv[:1])
