"""Gates puros de analyzer: sin subprocess, sin dependencias del registro.

Viven separados de runner.py (partición fachada, TEST-007): runner conserva
el registro, los tiers, los gates que disparan procesos y los que los tests
parchean por ruta de módulo.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from tools.wct.accept.pipeline import ir_dry, parse_feature
from tools.wct.archmetrics.analyzer import analyze as analyze_architecture
from tools.wct.cognitive.engine import scan as scan_cognitive
from tools.wct.dry.analyzer import analyze as analyze_dry
from tools.wct.integrity.engine import violations as integrity_violations
from tools.wct.introvert.analyzer import analyze as analyze_tests
from tools.wct.model import GateResult, Status
from tools.wct.ratchet.engine import (
    baseline,
    compare,
    debt_findings,
    ignores_count,
    ignores_findings,
    suppression_count,
    suppression_findings,
)
from tools.wct.rules.engine import drift
from tools.wct.size.engine import oversized as size_oversized


def _result(gate_id: str, started: float, findings: list[str], ok: str) -> GateResult:
    status = Status.FAIL if findings else Status.PASS
    return GateResult(
        gate_id,
        status,
        findings[0] if findings else ok,
        int((time.monotonic() - started) * 1000),
        findings[:50],
    )


def gate_meta_integrity(root: Path) -> GateResult:
    started = time.monotonic()
    return _result(
        "G-META-1",
        started,
        integrity_violations(root),
        "configuración protegida coincide con integrity.lock",
    )


def gate_rules_drift(root: Path) -> GateResult:
    started = time.monotonic()
    findings = [
        f"regla generada ausente o divergente: {p.relative_to(root)}"
        for p in drift(root)
    ]
    return _result(
        "G-RULES-DRIFT", started, findings, "copias por proveedor sincronizadas"
    )


def gate_suppressions(root: Path) -> GateResult:
    started = time.monotonic()
    findings = suppression_findings(root) + ignores_findings(root)
    current = suppression_count(root)
    base = baseline(root, "suppressions")
    if not compare(current, base):
        findings.append(f"ratchet: {current} > baseline {base['value']}")
    ignored = ignores_count(root)
    ignores_base = baseline(root, "per-file-ignores")
    if not compare(ignored, ignores_base):
        findings.append(
            f"ratchet per-file-ignores: {ignored} > baseline {ignores_base['value']}"
        )
    return _result("G-SUPPRESS", started, findings, "sin erosión por supresiones")


def gate_debt(root: Path) -> GateResult:
    started = time.monotonic()
    findings = debt_findings(root)
    base = baseline(root, "debt-markers")
    if not compare(len(findings), base):
        findings.append(f"ratchet: {len(findings)} > baseline {base['value']}")
    return _result("G-DEBT", started, findings, "deuda diferida trazable")


def gate_archmetrics(root: Path) -> GateResult:
    started = time.monotonic()
    report = analyze_architecture(root)
    findings = list(report["violations"])
    zones = [item for item in report["metrics"] if item["zone"] != "healthy"]
    if not compare(len(zones), baseline(root, "archmetrics-zones")):
        findings.extend(
            f"{item['package']}: zone={item['zone']} D={item['distance']:.3f}"
            for item in zones
        )
    return _result(
        "G-ARCHMETRICS",
        started,
        findings,
        "dependency graph y métricas A/I/D saludables",
    )


def gate_dry(root: Path) -> GateResult:
    started = time.monotonic()
    report = analyze_dry(root)
    findings = list(report["errors"])
    for item in report["candidates"]:
        if item["ai_actionability"] == "EXTRACT":
            findings.append(
                f"{item['left']['file']}:{item['left']['start']} ~ "
                f"{item['right']['file']}:{item['right']['start']} "
                f"score={item['score']} pressure={item['extraction_pressure']}"
            )
    return _result("G-DRY", started, findings, "sin duplicación estructural accionable")


def gate_introvert(root: Path) -> GateResult:
    started = time.monotonic()
    report = analyze_tests(root)
    current = int(report["counts"].get("introverted", 0))
    base = baseline(root, "introverted-tests")
    findings = [
        f"{item['file']}:{item['line']}: {item['test']}: {item['reason']}"
        for item in report["tests"]
        if item["verdict"] == "introverted"
    ]
    if compare(current, base):
        findings = []
    return _result("G-INTROVERT", started, findings, "honestidad de tests no retrocede")


def gate_accept(root: Path) -> GateResult:
    started = time.monotonic()
    findings: list[str] = []
    for path in sorted((root / "features").glob("*.feature")):
        try:
            report = ir_dry(parse_feature(path))
            findings.extend(
                f"{path.relative_to(root)}:{item['line']}: {item['kind']}: {item['message']}"
                for item in report["findings"]
            )
        except ValueError as exc:
            findings.append(str(exc))
    return _result(
        "G-ACCEPT", started, findings, "Gherkin parseable y sin repetición estructural"
    )


def gate_size(root: Path) -> GateResult:
    started = time.monotonic()
    report = size_oversized(root)
    base = baseline(root, "file-size")
    allowed = {str(name) for name in base["files"]}
    findings = [
        f"{item['file']}: {item['loc']} LOC > límite {report['limit']}"
        for item in report["files"]
        if item["file"] not in allowed
    ]
    if not compare(len(report["files"]), base):
        findings.append(f"ratchet: {len(report['files'])} > baseline {base['value']}")
    return _result(
        "G-SIZE", started, findings, "archivos dentro del presupuesto de líneas"
    )


def gate_cognitive(root: Path) -> GateResult:
    started = time.monotonic()
    report = scan_cognitive(root)
    base_path = root / "governance/baselines/g-cognitive.json"
    allowed: set[str] = set()
    base = None
    if base_path.is_file():
        try:
            base = baseline(root, "g-cognitive")
            for item in base.get("violators", []):
                if isinstance(item, str):
                    allowed.add(item)
                elif isinstance(item, dict):
                    allowed.add(f"{item.get('file')}::{item.get('function')}")
                    if item.get("file"):
                        allowed.add(str(item.get("file")))
            for f in base.get("files", []):
                allowed.add(str(f))
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            base = None

    findings = [
        f"{item['file']}:{item['line']}: {item['function']}: "
        f"cognitiva {item['score']} > {report['limit']}"
        for item in report["functions"]
        if f"{item['file']}::{item['function']}" not in allowed
        and item["file"] not in allowed
    ]
    if base is not None and not compare(len(report["functions"]), base):
        findings.append(
            f"ratchet: {len(report['functions'])} > baseline {base['value']}"
        )
    return _result(
        "G-COGNITIVE", started, findings, "anidamiento dentro del umbral cognitivo"
    )


def _captured(root: Path, command: list[str]) -> tuple[Status, str, str]:
    """Ejecuta un comando del gate y resume: status, summary, salida completa."""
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


def gate_docstrings(root: Path) -> GateResult:
    """El piso vive en la baseline de ratchet (docstring-coverage), no en el comando."""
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
