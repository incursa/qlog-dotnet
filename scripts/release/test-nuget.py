"""Exercise the producer on temporary copies of the actual Release packages, offline."""
import hashlib
import json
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

    def test_invalid_modes_stop_before_download(self):
        for enabled, sign, promote in (("false", "true", "false"), ("false", "false", "true"),
                                       ("true", "true", "true"), ("true", "false", "false")):
            with self.subTest(enabled=enabled, sign=sign, promote=promote), patch.dict(
                    os.environ, PROFILE="nuget-packages", SIGNED_ONLY=enabled, SIGN_ONLY=sign, PROMOTION=promote):
                with self.assertRaisesRegex(ValueError, "exactly one explicit mode"):
                    PRODUCER["main"]()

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
