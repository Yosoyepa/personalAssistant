"""Registro de gates, tiers y orquestación.

Partición fachada (TEST-007): los gates puros de analyzer viven en
checks.py; aquí quedan el registro, los gates que disparan procesos
externos y los que los tests parchean por ruta de módulo.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from tools.wct.config import load_config
from tools.wct.gate.checks import (
    _result,
    gate_accept,
    gate_archmetrics,
    gate_cognitive,
    gate_debt,
    gate_dry,
    gate_introvert,
    gate_meta_integrity,
    gate_rules_drift,
    gate_size,
    gate_suppressions,
)
from tools.wct.model import GateResult, Status
from tools.wct.mutate.engine import scan as scan_mutations
from tools.wct.ratchet.engine import baseline
from tools.wct.rules.engine import rule_documents
from tools.wct.util.git import remote_base

Gate = Callable[[Path], GateResult]


def _captured(root: Path, command: list[str]) -> tuple[Status, str, str]:
    completed = subprocess.run(
        command, cwd=root, text=True, capture_output=True, check=False
    )
    output = (completed.stdout + "\n" + completed.stderr).strip()
    status = Status.PASS if completed.returncode == 0 else Status.FAIL
    summary = (
        "ok"
        if status is Status.PASS
        else (output.splitlines()[-1] if output else f"exit {completed.returncode}")
    )
    return status, summary, output


def gate_meta_rules(root: Path) -> GateResult:
    started = time.monotonic()
    known = set(REGISTRY) | {"human"}
    findings: list[str] = []
    for document in rule_documents(root):
        for rule in document.get("rules", []):
            checks = rule.get("verified_by")
            if not checks:
                findings.append(f"{rule.get('id', '?')}: falta verified_by")
                continue
            unknown = sorted(set(checks) - known)
            if unknown:
                findings.append(
                    f"{rule['id']}: gates desconocidos: {', '.join(unknown)}"
                )
    return _result(
        "G-META-2",
        started,
        findings,
        "todas las reglas nombran verificadores conocidos",
    )


def external(gate_id: str, command: list[str], *, optional: bool = False) -> Gate:
    def run(root: Path) -> GateResult:
        started = time.monotonic()
        executable = command[0]
        if shutil.which(executable) is None:
            status = Status.SKIP if optional else Status.ERROR
            return GateResult(
                gate_id,
                status,
                f"herramienta ausente: {executable}",
                int((time.monotonic() - started) * 1000),
                command=" ".join(command),
            )
        status, summary, output = _captured(root, command)
        return GateResult(
            gate_id,
            status,
            summary,
            int((time.monotonic() - started) * 1000),
            output.splitlines()[-50:],
            " ".join(command),
        )

    return run


def gate_coverage_diff(root: Path) -> GateResult:
    started = time.monotonic()
    if shutil.which("diff-cover") is None:
        return GateResult("G-COV-DIFF", Status.ERROR, "herramienta ausente: diff-cover")
    base = remote_base(root)
    if base is None:
        return GateResult(
            "G-COV-DIFF",
            Status.ERROR,
            "sin rama base resoluble: no encontré origin/main ni main",
        )
    command = [
        "diff-cover",
        "build/coverage/lcov.info",
        "--compare-branch",
        base,
        "--fail-under",
        "90",
        "--include-untracked",
    ]
    status, summary, output = _captured(root, command)
    return GateResult(
        "G-COV-DIFF",
        status,
        summary,
        int((time.monotonic() - started) * 1000),
        output.splitlines()[-50:],
        " ".join(command),
    )


MANIFEST_DIAGNOSTICS = {
    "legacy": "manifiesto schema 1: toda función cuenta como cambiada; regenera con 'wct mutate update-manifest'",
    "missing": "manifiesto ausente: toda función cuenta como cambiada; genera con 'wct mutate update-manifest'",
}


def gate_mutation_sites(root: Path) -> GateResult:
    started = time.monotonic()
    report = scan_mutations(root)
    findings = [
        f"{item['file']}: excede max_sites_per_file con funciones cambiadas"
        for item in report["files"]
        if item["over_limit"] and item["changed_functions"]
    ]
    diagnostic = MANIFEST_DIAGNOSTICS.get(report.get("manifest") or "")
    if findings and diagnostic:
        findings.insert(0, diagnostic)
    return _result(
        "G-MUT-SITES", started, findings, "archivos dentro del presupuesto de mutación"
    )


def gate_audit(root: Path) -> GateResult:
    started = time.monotonic()
    for executable in ("uv", "pip-audit"):
        if shutil.which(executable) is None:
            return GateResult(
                "G-AUDIT", Status.ERROR, f"herramienta ausente: {executable}"
            )
    exported = subprocess.run(
        [
            "uv",
            "export",
            "--frozen",
            "--no-dev",
            "--no-emit-project",
            "--no-hashes",
            "--format",
            "requirements.txt",
        ],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
    )
    if exported.returncode:
        return _result("G-AUDIT", started, [exported.stderr.strip()], "")
    with tempfile.TemporaryDirectory(prefix="wct-audit-") as directory:
        requirements = Path(directory) / "requirements.txt"
        requirements.write_text(exported.stdout, encoding="utf-8")
        audited = subprocess.run(
            ["pip-audit", "--requirement", str(requirements)],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        )
    output = (audited.stdout + "\n" + audited.stderr).strip()
    findings = output.splitlines() if audited.returncode else []
    return _result(
        "G-AUDIT", started, findings, "dependencias desplegables sin CVEs conocidas"
    )


def _audited_secrets(root: Path) -> set[tuple[str, str]]:
    secrets_baseline = root / ".secrets.baseline"
    if not secrets_baseline.is_file():
        return set()
    document = json.loads(secrets_baseline.read_text(encoding="utf-8"))
    return {
        (filename, str(item.get("hashed_secret", "")))
        for filename, items in document.get("results", {}).items()
        for item in items
    }


def gate_secrets(root: Path) -> GateResult:
    started = time.monotonic()
    if shutil.which("detect-secrets") is None:
        return GateResult(
            "G-SECRET", Status.ERROR, "herramienta ausente: detect-secrets"
        )
    paths = [
        "src",
        "tools",
        "governance",
        ".claude",
        "skills",
        "plugins",
        ".github",
        "pyproject.toml",
        ".pre-commit-config.yaml",
    ]
    completed = subprocess.run(
        [
            "detect-secrets",
            "scan",
            "--slim",
            "--exclude-files",
            "^governance/generated/",
            *paths,
        ],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
    )
    if completed.returncode:
        return _result("G-SECRET", started, [completed.stderr.strip()], "")
    raw = completed.stdout.strip()
    document = json.loads(raw) if raw else {}
    results = document.get("results", {})
    audited = _audited_secrets(root)
    findings = [
        f"{filename}:{item.get('line_number', '?')}: posible {item['type']}"
        for filename, items in results.items()
        for item in items
        if (filename, str(item.get("hashed_secret", ""))) not in audited
    ]
    return _result("G-SECRET", started, findings, "sin secretos nuevos")


def gate_docstrings(root: Path) -> GateResult:
    started = time.monotonic()
    if shutil.which("interrogate") is None:
        return GateResult("G-DOC", Status.SKIP, "herramienta ausente: interrogate")
    floor = int(float(baseline(root, "docstring-coverage")["value"]))
    command = ["interrogate", "src", "--fail-under", str(floor)]
    status, summary, output = _captured(root, command)
    return GateResult(
        "G-DOC",
        status,
        summary,
        int((time.monotonic() - started) * 1000),
        output.splitlines()[-50:],
        " ".join(command),
    )


def alias(gate_id: str, target: Gate) -> Gate:
    def run(root: Path) -> GateResult:
        result = target(root)
        return GateResult(
            gate_id,
            result.status,
            result.summary,
            result.duration_ms,
            result.details,
            result.command,
        )

    return run


REGISTRY: dict[str, Gate] = {
    "G-META-1": gate_meta_integrity,
    "G-META-2": gate_meta_rules,
    "G-RULES-DRIFT": gate_rules_drift,
    "G-SUPPRESS": gate_suppressions,
    "G-DEBT": gate_debt,
    "G-LINT": external("G-LINT", ["ruff", "check"]),
    "G-FMT": external("G-FMT", ["ruff", "format", "--check"]),
    "G-TYPE": external("G-TYPE", ["mypy", "src"]),
    "G-TEST": external("G-TEST", ["pytest", "-q"]),
    "G-ARCH": external("G-ARCH", ["lint-imports"]),
    "G-DEPS": external(
        "G-DEPS", ["deptry", "src", "--known-first-party", "personal_assistant"]
    ),
    "G-DEAD": external(
        "G-DEAD",
        [
            "vulture",
            "src",
            "tools/wct",
            "tools/vulture_whitelist.py",
            "--min-confidence",
            "80",
        ],
    ),
    "G-SAST-BANDIT": external(
        "G-SAST-BANDIT", ["bandit", "-q", "-c", "pyproject.toml", "-r", "src"]
    ),
    "G-SAST-SEMGREP": external(
        "G-SAST-SEMGREP",
        [
            "semgrep",
            "--quiet",
            "--error",
            "--severity",
            "ERROR",
            "--config",
            "governance/semgrep",
        ],
        optional=True,
    ),
    "G-AUDIT": gate_audit,
    "G-ARCHMETRICS": gate_archmetrics,
    "G-DRY": gate_dry,
    "G-INTROVERT": gate_introvert,
    "G-MUT-SITES": gate_mutation_sites,
    "G-ACCEPT": gate_accept,
    "G-SIZE": gate_size,
    "G-COGNITIVE": gate_cognitive,
    "G-CRAP": external(
        "G-CRAP",
        ["crap4py", "src", "--lcov", "build/coverage/lcov.info", "--max-crap", "6"],
        optional=True,
    ),
    "G-CC": external(
        "G-CC",
        [
            "xenon",
            "--max-absolute",
            "B",
            "--max-modules",
            "A",
            "--max-average",
            "A",
            "src",
        ],
        optional=True,
    ),
    "G-COV-TOTAL": external(
        "G-COV-TOTAL",
        [
            "pytest",
            "--cov",
            "--cov-branch",
            "--cov-report=lcov:build/coverage/lcov.info",
            "-q",
        ],
    ),
    "G-COV-DIFF": gate_coverage_diff,
    "G-DOC": gate_docstrings,
    "G-SECRET": gate_secrets,
    "G-PROP": external("G-PROP", ["pytest", "-q", "tests/property"]),
    "G-TEST-RANDOM": external(
        "G-TEST-RANDOM", ["pytest", "-q", "--randomly-seed=last"], optional=True
    ),
    "G-DRY-TOK": external(
        "G-DRY-TOK", ["jscpd", "src", "tools", "--exit-code", "1"], optional=True
    ),
    "G-SBOM": external(
        "G-SBOM",
        ["cyclonedx-py", "environment", "--output-file", "build/sbom.json"],
        optional=True,
    ),
    "G-COMMIT-MSG": external(
        "G-COMMIT-MSG",
        ["cz", "check", "--commit-msg-file", ".git/COMMIT_EDITMSG"],
        optional=True,
    ),
    "G-MUT": external("G-MUT", ["mutmut", "run"], optional=True),
    "G-ACCEPT-MUT": external(
        "G-ACCEPT-MUT", ["wct", "accept", "mutate"], optional=True
    ),
    "G-REDTEAM": external(
        "G-REDTEAM", ["uv", "run", "python", "-m", "tools.wct", "selftest", "redteam"]
    ),
}

REGISTRY.update(
    {
        "G-ARCH-CYCLE": alias("G-ARCH-CYCLE", gate_archmetrics),
        "G-CVE": alias("G-CVE", REGISTRY["G-AUDIT"]),
        "G-HOOKS-WIRED": external(
            "G-HOOKS-WIRED",
            ["uv", "run", "python", "-m", "tools.wct", "doctor"],
            optional=False,
        ),
        "G-IMPORT-ORDER": alias("G-IMPORT-ORDER", REGISTRY["G-LINT"]),
        "G-RULES-SYNC": alias("G-RULES-SYNC", gate_rules_drift),
        "G-SAST": alias("G-SAST", REGISTRY["G-SAST-BANDIT"]),
        "G-TEST-FAST": alias("G-TEST-FAST", REGISTRY["G-TEST"]),
        "G-TODO": alias("G-TODO", gate_debt),
    }
)

_COMMIT_GATES = [
    "G-META-1",
    "G-META-2",
    "G-RULES-DRIFT",
    "G-SUPPRESS",
    "G-DEBT",
    "G-LINT",
    "G-FMT",
    "G-TYPE",
    "G-TEST",
    "G-ARCH",
    "G-ARCHMETRICS",
    "G-DEPS",
    "G-DEAD",
    "G-SAST-BANDIT",
    "G-SECRET",
    "G-MUT-SITES",
    "G-ACCEPT",
    "G-SIZE",
    "G-COGNITIVE",
]

TIERS: dict[str, list[str]] = {
    "fast": [
        "G-META-2",
        "G-RULES-DRIFT",
        "G-SUPPRESS",
        "G-DEBT",
        "G-LINT",
        "G-FMT",
        "G-TYPE",
    ],
    "commit": list(_COMMIT_GATES),
    "full": [
        "G-META-1",
        "G-META-2",
        "G-RULES-DRIFT",
        "G-SUPPRESS",
        "G-DEBT",
        "G-LINT",
        "G-FMT",
        "G-TYPE",
        "G-TEST",
        "G-COV-TOTAL",
        "G-CRAP",
        "G-CC",
        "G-ARCH",
        "G-ARCHMETRICS",
        "G-DEPS",
        "G-DEAD",
        "G-DRY",
        "G-DRY-TOK",
        "G-INTROVERT",
        "G-MUT-SITES",
        "G-ACCEPT",
        "G-SIZE",
        "G-COGNITIVE",
        "G-SAST-BANDIT",
        "G-SAST-SEMGREP",
        "G-SECRET",
        "G-AUDIT",
        "G-SBOM",
        "G-DOC",
        "G-REDTEAM",
    ],
    "pr": [
        *_COMMIT_GATES,
        "G-HOOKS-WIRED",
        "G-COV-TOTAL",
        "G-COV-DIFF",
        "G-REDTEAM",
    ],
}


def run_tier(root: Path, tier: str) -> list[GateResult]:
    _root, policy, _thresholds = load_config(root)
    required = policy.get("environment_required", {}).get(tier, [])
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        return [
            GateResult(
                "G-ENV",
                Status.ERROR,
                f"variables de entorno ausentes para el tier {tier}: {', '.join(missing)}",
            )
        ]
    disabled = set(policy.get("gates", {}).get("disabled", []))
    results: list[GateResult] = []
    for gate_id in TIERS[tier]:
        if gate_id in disabled:
            results.append(
                GateResult(gate_id, Status.SKIP, "desactivado por policy.yaml")
            )
        else:
            try:
                results.append(REGISTRY[gate_id](root))
            except Exception as exc:
                results.append(
                    GateResult(
                        gate_id,
                        Status.ERROR,
                        f"guard crash: {type(exc).__name__}: {exc}",
                    )
                )
    return results
