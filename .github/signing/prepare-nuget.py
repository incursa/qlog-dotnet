"""Prepare a flat, content-addressed signing request from a qualified build."""
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

ENV = os.environ
REPOSITORY = "incursa/qlog-dotnet"
PACKAGES = ("Incursa.Qlog", "Incursa.Qlog.Cbor", "Incursa.Qlog.Import", "Incursa.Qlog.Quic")
RIO_ICON = "285afd328504cf349935ac7f2f42956dde3c087e1736058356df9b1d19d71b11"
MANIFEST = "release-manifest.json"
VERSION = r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?"
FILE = r"[A-Za-z0-9][A-Za-z0-9._+-]{0,180}"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download(folder, limit):
    """Use only the named artifact from the first attempt of this run."""
    run = ENV["GITHUB_RUN_ID"]
    repo = ENV["GITHUB_REPOSITORY"]
    name = ENV["BUILD_ARTIFACT"]
    require(ENV["GITHUB_RUN_ATTEMPT"] == "1" and name.strip(), "Fresh build required")
    base = f"repos/{repo}/actions"
    data = json.loads(subprocess.check_output([
        "gh", "api", f"{base}/runs/{run}/artifacts?per_page=100"
    ]))
    require(data["total_count"] <= 100, "Unexpected artifact count")
    [item] = [a for a in data["artifacts"] if a["name"] == name]
    source = item["workflow_run"]
    require(not item["expired"] and str(source["id"]) == run
            and source["head_sha"] == ENV["GITHUB_SHA"] and source["head_branch"] == "main"
            and str(source["repository_id"]) == ENV["GITHUB_REPOSITORY_ID"]
            and source["head_repository_id"] == source["repository_id"]
            and 0 < item["size_in_bytes"] <= limit, "Wrong source or size")
    archive = folder / "build.zip"
    with archive.open("xb") as stream:
        subprocess.run(["gh", "api", f"{base}/artifacts/{item['id']}/zip"], stdout=stream, check=True)
    require(archive.stat().st_size == item["size_in_bytes"]
            and "sha256:" + digest(archive) == item["digest"], "Build archive digest mismatch")
    return archive


def unpack(archive, folder, limit):
    seen = set()
    with zipfile.ZipFile(archive) as bundle:
        members = bundle.infolist()
        require(len(members) <= 256 and sum(m.file_size for m in members) <= limit,
                "Build archive exceeds limits")
        for member in members:
            name = member.orig_filename
            # The shared build includes test reports. Never extract or sign them.
            if re.fullmatch(r"TestResults/unit/[A-Za-z0-9_.-]+[.]trx", name):
                continue
            require(re.fullmatch(FILE, name) and name.casefold() not in seen
                    and not stat.S_ISLNK(member.external_attr >> 16), "Unsafe build member")
            seen.add(name.casefold())
            with (folder / name).open("xb") as target, bundle.open(member) as source:
                while block := source.read(1024 * 1024):
                    target.write(block)


def package_index(rows):
    return {
        row["file"]: (row["sha256"], row["metadata"]["packageId"], row["metadata"]["packageVersion"])
        for row in rows
    }


def prepare(source, target, kind, identities, limit):
    expected = set(identities)
    require(expected == set(PACKAGES) and len(expected) == len(identities)
            and ENV["GITHUB_REPOSITORY"] == REPOSITORY
            and re.fullmatch("[a-f0-9]{40}", ENV["GITHUB_SHA"]), "Invalid signing policy")
    target.mkdir()
    items = []
    versions = set()
    for path, identity, version, metadata in list(payloads(source, expected)):
        require(identity in expected and re.fullmatch(FILE, path.name), "Unexpected payload")
        expected.remove(identity)
        require(len(version) <= 80 and re.fullmatch(VERSION, version, re.ASCII), "Invalid version")
        versions.add(version)
        output = target / path.name
        path.rename(output)
        items.append({"file": output.name, "metadata": metadata, "sha256": digest(output)})
    require(not expected and len(versions) == 1, "Missing payloads or mixed versions")
    requested = ENV.get("REQUESTED_VERSION", "").strip().removeprefix("v")
    require(not requested or requested in versions, "Package differs from the requested version")
    if (source / MANIFEST).exists():
        qualified = json.loads((source / MANIFEST).read_text(encoding="utf-8-sig"))
        require(qualified["artifactKind"] == kind
                and not any(k.casefold() == "signing" for k in qualified.get("artifactMetadata", {}))
                and qualified["sourceCommitSha"] == ENV["GITHUB_SHA"]
                and qualified["sourceRepository"].lower() == ENV["GITHUB_REPOSITORY"].lower()
                and qualified["releaseVersion"] in versions
                and len(qualified["artifacts"]) == len(items)
                and package_index(qualified["artifacts"])
                == package_index(items),
                "Qualified manifest disagrees with the package bytes or source")
    require(len(items) <= 64, "Atomic set exceeds signing service capacity")
    manifest = {
        "schemaVersion": 1, "artifactKind": kind, "releaseVersion": versions.pop(),
        "sourceRepository": ENV["GITHUB_REPOSITORY"], "sourceCommitSha": ENV["GITHUB_SHA"],
        "createdAt": datetime.now(timezone.utc).isoformat(), "artifacts": items,
        "artifactMetadata": {}, "evidence": [],
    }
    if ENV.get("PROMOTION") == "true":
        require(ENV.get("SIGN_ONLY") == "false" and ENV.get("SIGNED_ONLY") == "true",
                "Promotion requires explicit cutover and cannot be combined with sign-only")
        manifest["artifactMetadata"]["publicationDestination"] = "public"
    (target / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    require(sum(p.stat().st_size for p in target.iterdir()) <= limit, "Candidate exceeds size limit")


def require_pilot():
    """Apply the same policy before qualification and before reading any build artifact."""
    require(ENV.get("SIGNED_ONLY") == "true" and ENV.get("SIGN_ONLY") == "true"
            and ENV.get("PROMOTION") == "false" and ENV.get("REQUESTED_VERSION") == "1.1.4",
            "The 1.1.4 sign-only pilot requires signed releases enabled and promotion off")
    workflow = f"{REPOSITORY}/.github/workflows/publish-nuget-packages.yml@refs/heads/main"
    require(ENV.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and ENV.get("GITHUB_RUN_ATTEMPT") == "1"
            and ENV.get("GITHUB_REPOSITORY") == REPOSITORY and ENV.get("GITHUB_REPOSITORY_ID") == "1209564068"
            and ENV.get("GITHUB_REF") == "refs/heads/main" and ENV.get("GITHUB_REF_PROTECTED") == "true"
            and ENV.get("GITHUB_WORKFLOW_REF") == workflow and re.fullmatch("[0-9a-f]{40}", ENV.get("GITHUB_SHA", ""))
            and ENV.get("GITHUB_WORKFLOW_SHA") == ENV["GITHUB_SHA"], "Expected first protected main dispatch")
    event = json.loads(Path(ENV["GITHUB_EVENT_PATH"]).read_bytes())
    source = event["repository"]
    require(source.get("full_name") == REPOSITORY and source.get("id") == 1209564068
            and source.get("private") is False and source.get("fork") is False
            and source.get("default_branch") == "main", "Unexpected pilot repository")
    require(event.get("inputs") == {"version": ENV["REQUESTED_VERSION"], "sign_only": "true",
                                    "request_signed_promotion": "false"}, "Pilot inputs differ from dispatch")


def main():
    kind = ENV["PROFILE"]
    require(kind == "nuget-packages", "Unexpected signing profile")
    require_pilot()
    limit = 1024 ** 3
    with TemporaryDirectory(dir=ENV["RUNNER_TEMP"]) as tmp:
        root = Path(tmp)
        archive = download(root, limit)
        source = root / "payload"
        source.mkdir()
        unpack(archive, source, limit)
        prepare(source, Path(ENV["RUNNER_TEMP"]) / "candidate", kind, json.loads(ENV["IDENTITIES"]), limit)


def payloads(source, expected):
    import xml.etree.ElementTree as xml

    for path in sorted(source.iterdir()):
        if path.name == MANIFEST:
            continue
        require(path.is_file() and not path.is_symlink() and path.suffix == ".nupkg"
                and path.stat().st_size <= 128 * 1024**2, "Unexpected package input")
        with zipfile.ZipFile(path) as package:
            entries = package.infolist()
            require(not any(e.filename.lower() == ".signature.p7s" for e in entries),
                    "Package already signed")
            require(len(entries) == 8 and all(
                0 < e.file_size <= 32 * 1024**2 and e.filename == e.orig_filename
                and not stat.S_ISLNK(e.external_attr >> 16) for e in entries)
                and sum(e.file_size for e in entries) <= 128 * 1024**2, "Invalid package layout")
            [entry] = [e for e in entries if e.filename.endswith(".nuspec")]
            require(entry.file_size <= 256 * 1024 and "/" not in entry.filename, "Invalid nuspec")
            data = package.read(entry).decode("utf-8-sig")
            require("\0" not in data and "<!" not in data, "Invalid XML")
            [node] = xml.fromstring(data).findall("{*}metadata")
            [identity] = node.findall("{*}id")
            [revision] = node.findall("{*}version")
            package_id, version = identity.text, revision.text
            require(package_id in expected and path.name == f"{package_id}.{version}.nupkg",
                    "Package identity mismatch")
            for key, value in (("authors", "Incursa LLC"), ("license", "Apache-2.0"),
                               ("icon", "icon.png"), ("readme", "README.md"),
                               ("projectUrl", f"https://github.com/{REPOSITORY}")):
                [field] = node.findall("{*}" + key)
                require(field.text == value and (key != "license" or field.get("type") == "expression"),
                        f"Unexpected {key} in {path.name}")
            [repo] = node.findall("{*}repository")
            require(repo.get("type") == "git" and repo.get("url") == f"https://github.com/{REPOSITORY}"
                    and repo.get("commit") == ENV["GITHUB_SHA"], "Package source mismatch")
            [core] = [name for name in package.namelist() if re.fullmatch(
                r"package/services/metadata/core-properties/[a-f0-9]{32}\.psmdcp", name)]
            library = f"lib/net10.0/{package_id}"
            require(set(package.namelist()) == {
                "_rels/.rels", "[Content_Types].xml", core, f"{package_id}.nuspec",
                "README.md", "icon.png", library + ".dll", library + ".xml",
            }, "Unexpected package members")
            require(hashlib.sha256(package.read("icon.png")).hexdigest() == RIO_ICON, "Wrong Rio icon")
            yield path, package_id, version, {"packageId": package_id, "packageVersion": version}


if __name__ == "__main__":
    if sys.argv[1:] == ["--check-pilot"]:
        require_pilot()
    else:
        require(len(sys.argv) == 1, "Unexpected arguments")
        main()
