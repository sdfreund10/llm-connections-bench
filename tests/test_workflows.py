import os
import re
import shlex
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def _workflow_push_paths(workflow_path: Path) -> list[str]:
    lines = workflow_path.read_text().splitlines()
    paths: list[str] = []
    in_paths = False
    paths_indent = 0
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if in_paths:
            if indent <= paths_indent and not stripped.startswith("-"):
                break
            if stripped.startswith("-"):
                entry = stripped[1:].strip().strip("'\"")
                paths.append(entry)
        elif stripped == "paths:":
            in_paths = True
            paths_indent = indent
    assert paths, f"No push paths found in {workflow_path}"
    return paths


def _dockerignore_patterns() -> list[str]:
    ignore_file = ROOT / ".dockerignore"
    if not ignore_file.exists():
        return []
    patterns: list[str] = []
    for raw in ignore_file.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        patterns.append(line.rstrip("/"))
    return patterns


def _is_dockerignored(rel_path: str, patterns: list[str]) -> bool:
    posix = PurePosixPath(rel_path)
    for pattern in patterns:
        if (
            posix.full_match(pattern)
            or posix.full_match(f"{pattern}/**")
            or any(part == pattern for part in posix.parts)
        ):
            return True
    return False


def _dockerfile_copy_files() -> list[str]:
    ignore_patterns = _dockerignore_patterns()
    copied: set[str] = {"Dockerfile"}

    for raw in (ROOT / "Dockerfile").read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if not line.upper().startswith("COPY "):
            continue
        parts = shlex.split(line)
        sources = [token for token in parts[1:-1] if not token.startswith("--")]
        for src in sources:
            src_path = ROOT / src
            if src_path.is_file():
                rel = src_path.relative_to(ROOT).as_posix()
                if not _is_dockerignored(rel, ignore_patterns):
                    copied.add(rel)
            elif src_path.is_dir():
                for dirpath, dirnames, filenames in os.walk(src_path):
                    dir_rel = Path(dirpath).relative_to(ROOT).as_posix()
                    dirnames[:] = [
                        d
                        for d in dirnames
                        if not _is_dockerignored(f"{dir_rel}/{d}", ignore_patterns)
                    ]
                    for name in filenames:
                        rel = f"{dir_rel}/{name}"
                        if not _is_dockerignored(rel, ignore_patterns):
                            copied.add(rel)

    return sorted(copied)


def _matches_any(rel_path: str, patterns: list[str]) -> bool:
    posix = PurePosixPath(rel_path)
    return any(posix.full_match(pattern) for pattern in patterns)


def test_build_image_paths_cover_all_dockerfile_inputs():
    patterns = _workflow_push_paths(WORKFLOWS / "build-image.yml")
    uncovered = [
        rel
        for rel in _dockerfile_copy_files()
        if not _matches_any(rel, patterns)
    ]
    assert uncovered == [], (
        "Dockerfile COPY inputs missing from .github/workflows/build-image.yml on.push.paths: "
        f"{uncovered}"
    )


def test_deploy_site_paths_cover_invoked_scripts():
    deploy_workflow = WORKFLOWS / "deploy-site.yml"
    patterns = _workflow_push_paths(deploy_workflow)
    text = deploy_workflow.read_text()
    invoked = sorted(set(re.findall(r"(?:\./)?(scripts/[\w.-]+)", text)))
    uncovered = [script for script in invoked if not _matches_any(script, patterns)]
    assert uncovered == [], (
        "Scripts invoked by .github/workflows/deploy-site.yml missing from on.push.paths: "
        f"{uncovered}"
    )
