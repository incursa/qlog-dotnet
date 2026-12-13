---
title: "Maintainer Readiness"
---

# Maintainer Readiness

This document is the local maintainer handoff for `Incursa.Qlog`. It records the repository boundary, validation contract, and release responsibilities.

## Repository Purpose

`Incursa.Qlog` is a requirements-driven .NET qlog library set. The repository owns the retained qlog model, JSON and CBOR serialization surfaces, import and rehydration helpers, a bounded QUIC vocabulary package, and the SpecTrace corpus that defines the current implementation boundary.

The core package is not QUIC-specific. QUIC support is intentionally isolated in `Incursa.Qlog.Quic` so the qlog model and serializers can also support non-QUIC operation timelines when those behaviors are represented in the requirements corpus.

## Public Package Surface

The repository builds four packable packages:

- `Incursa.Qlog`: core qlog file, trace, event, value, vantage-point, reference-time, extension-data, contained JSON, and sequential JSON Text Sequences surface.
- `Incursa.Qlog.Cbor`: sibling contained CBOR serializer built on the retained `Incursa.Qlog` model.
- `Incursa.Qlog.Import`: sibling import and rehydration utilities for contained JSON, sequential JSON Text Sequences, and contained CBOR artifacts.
- `Incursa.Qlog.Quic`: bounded QUIC event vocabulary, known values, payload types, schema metadata, and event builders built on `Incursa.Qlog`.

Public API compatibility is tracked with `PublicAPI.Shipped.txt` and `PublicAPI.Unshipped.txt` files in each package project. Treat shipped baseline changes as release-significant.

## Architecture And Layout

- `Incursa.Qlog.slnx` includes the package projects, benchmark project, and test projects.
- `src/Incursa.Qlog/` contains the core retained model plus JSON serializers and capture/sink infrastructure.
- `src/Incursa.Qlog.Cbor/` contains contained CBOR serialization over the retained model.
- `src/Incursa.Qlog.Import/` contains import and rehydration entry points without moving parser dependencies into the core package.
- `src/Incursa.Qlog.Quic/` contains the QUIC vocabulary layer and typed event builders.
- `tests/Incursa.Qlog.Tests/` covers the core model, JSON serializers, capture, sinks, CBOR writer behavior, and release-versioning scripts.
- `tests/Incursa.Qlog.Import.Tests/` covers import and rehydration behavior.
- `tests/Incursa.Qlog.Quic.Tests/` covers QUIC vocabulary behavior and recorded fixture hydration.
- `benchmarks/` contains BenchmarkDotNet baselines for representative qlog overhead checks.
- `specs/requirements/qlog/` is the canonical requirements surface.
- `specs/architecture/qlog/`, `specs/work-items/qlog/`, and `specs/verification/qlog/` trace design, planned work, and proof expectations back to the requirements.
- `specs/generated/qlog/` records source provenance, source snapshots, implementation-slice notes, and scope-boundary material.

The design keeps serializer/import families as sibling packages when they would add dependencies or evolution pressure to the core model. Do not fold import, replay, or protocol-specific vocabulary into `Incursa.Qlog` unless the requirements and architecture are updated first.

## Local Build And Test

Use local commands as the proof surface. Do not treat GitHub Actions as the proof for maintainer changes.

```powershell
dotnet restore Incursa.Qlog.slnx
dotnet build Incursa.Qlog.slnx --no-restore --configuration Release
dotnet test Incursa.Qlog.slnx --no-build --configuration Release -v minimal
```

Run SpecTrace validation when requirements, architecture, work items, verification artifacts, or SpecTrace helper scripts change:

```powershell
pwsh -NoProfile -File scripts/Validate-SpecTraceJson.ps1
pwsh -NoProfile -File scripts/Test-RequirementHomeCoverage.ps1
```

Run the public API/versioning smoke before release-facing changes:

```powershell
pwsh -NoProfile -File scripts/release/Invoke-ReleaseVersioning.ps1 -CalculateOnly
pwsh -NoProfile -File scripts/release/validate-public-api-versioning.ps1 -Tag v1.1.4
```

Use the target tag that matches the release being prepared.

## Pack Validation

Build first, then pack all package projects with `--no-build` so packaging is validated against the same compiled output:

```powershell
New-Item -ItemType Directory -Force artifacts/packages | Out-Null
dotnet pack src/Incursa.Qlog/Incursa.Qlog.csproj --configuration Release --no-build --output artifacts/packages /p:ContinuousIntegrationBuild=true
dotnet pack src/Incursa.Qlog.Cbor/Incursa.Qlog.Cbor.csproj --configuration Release --no-build --output artifacts/packages /p:ContinuousIntegrationBuild=true
dotnet pack src/Incursa.Qlog.Import/Incursa.Qlog.Import.csproj --configuration Release --no-build --output artifacts/packages /p:ContinuousIntegrationBuild=true
dotnet pack src/Incursa.Qlog.Quic/Incursa.Qlog.Quic.csproj --configuration Release --no-build --output artifacts/packages /p:ContinuousIntegrationBuild=true
python -I -B scripts/release/test-nuget.py artifacts/packages
```

Use Python 3.11 or later and a fresh package directory. The offline check runs the producer against temporary copies of all four packages and compares their contents with the Release outputs. Symbol packages stay local. The check needs no feed credentials and makes no signing request.

The batch tests simulate artifact readback for sign-only and public promotion. They verify the pinned Qlog ownership record, all package digests, the source revision and the destination. A sign-only archive cannot be promoted. Keep the two producer guards and the Qlog profile synchronized with the reviewed signing policy. When updating them, verify the source revision and checksums, then rerun both handoff modes and the rejection tests.

Do not commit `artifacts/`, `bin/`, or `obj/` outputs.

## Release And Versioning

`Directory.Build.props` owns the package version and shared NuGet metadata.

Release readiness depends on:

- a clean working tree before release preparation;
- current shipped/unshipped public API baselines for every package;
- passing solution restore, build, tests, SpecTrace validation, and package validation;
- a stable version of the form `<major>.<minor>.<patch>` that no package in the set has published to NuGet.org.

Tag pushes and manual validation with both signing inputs off perform qualification only. Only the pinned version can request signed promotion on a first protected main dispatch with signed releases enabled and standalone signing off. The producer stages an attested candidate and checks the recorded environment approval before emitting the handoff. It cannot submit a signing request or publish packages. Each DLL must be signed and verified before its NuGet package receives an author signature. Public promotion also requires separate approval of the attested candidate and central publication authorization.

The release helper calculates the minimum increment from the latest release tag and public API baseline deltas. Automatic calculation keeps an already staged version that satisfies that increment.

```powershell
pwsh -NoProfile -File scripts/release/Invoke-ReleaseVersioning.ps1 -CalculateOnly
```

Do not publish or push release tags as part of routine documentation readiness work.

## Readiness Contract

Local maintainer readiness is strong when the local restore, build, test, SpecTrace validation, requirement-home coverage audit, package validation, and `git diff --check` all pass.

Stable enough to rely on:

- core qlog retained model and contained JSON/sequential JSON Text Sequences serializers;
- contained CBOR serializer in the sibling package;
- import and rehydration for contained JSON, sequential JSON Text Sequences, and contained CBOR;
- bounded QUIC vocabulary and typed event builders for the implemented event families;
- requirement-homed tests and SpecTrace validation over the qlog corpus;
- public API baseline tracking for package compatibility review.

The following boundaries require explicit requirements and evidence when they change:

- qlog draft parity and source snapshot provenance;
- protocol vocabularies outside the implemented requirement families;
- public API baselines and package compatibility.

## Requirement Gaps

The authoritative open requirement gaps live in [`../specs/requirements/qlog/REQUIREMENT-GAPS.md`](../specs/requirements/qlog/REQUIREMENT-GAPS.md). Use that artifact, rather than this maintainer guide, for scope and follow-up tracking.
