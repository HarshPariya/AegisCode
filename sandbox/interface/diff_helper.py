"""Shared helper to compute accurate per-file DiffSummary inside any SandboxProvider."""
from typing import Dict, List
from packages.contracts.models import DiffSummary, FileDiff


def _count_patch_lines(patch: str) -> tuple[int, int]:
    adds = 0
    dels = 0
    for line in patch.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            adds += 1
        elif line.startswith("-"):
            dels += 1
    return adds, dels


def _split_git_diff_by_file(raw_diff: str) -> Dict[str, str]:
    """Split a combined `git diff` output into per-file unified patches."""
    patches: Dict[str, str] = {}
    if not raw_diff:
        return patches
    current_file: str | None = None
    current_lines: List[str] = []

    for line in raw_diff.splitlines():
        if line.startswith("diff --git "):
            if current_file is not None:
                patches[current_file] = "\n".join(current_lines)
            parts = line.split(" ")
            # diff --git a/path b/path
            if len(parts) >= 4:
                b_path = parts[3]
                current_file = b_path[2:] if b_path.startswith("b/") else b_path
            else:
                current_file = None
            current_lines = [line]
        elif current_file is not None:
            current_lines.append(line)

    if current_file is not None:
        patches[current_file] = "\n".join(current_lines)
    return patches


_IGNORED_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    ".next",
    ".venv",
    "venv",
}
_IGNORED_EXTS = (".pyc", ".pyo", ".pyd")


def _is_ignored_artifact(fpath: str) -> bool:
    norm = fpath.replace("\\", "/").strip("/")
    if not norm or fpath.endswith("/"):
        return True
    parts = norm.split("/")
    if any(p in _IGNORED_DIRS for p in parts):
        return True
    return norm.endswith(_IGNORED_EXTS)


async def collect_git_diff_summary(sandbox, workspace_id: str) -> DiffSummary:
    """Inspect git status and build accurate per-file DiffSummary."""
    status_res = await sandbox.execute_command(workspace_id, "git status --porcelain -uall")
    if status_res.exit_code != 0 or not status_res.stdout.strip():
        return DiffSummary()

    tracked_diff_res = await sandbox.execute_command(workspace_id, "git diff -U3")
    per_file_patches = _split_git_diff_by_file(tracked_diff_res.stdout or "")

    diff_files: List[FileDiff] = []
    total_add = 0
    total_del = 0

    for line in status_res.stdout.splitlines():
        if len(line) < 4:
            continue
        status_code = line[:2]
        fpath = line[3:].strip().strip('"')
        if " -> " in fpath:
            fpath = fpath.split(" -> ", 1)[1].strip('"')
        if _is_ignored_artifact(fpath):
            continue

        if "?" in status_code or "A" in status_code:
            status_str = "added"
            try:
                content = await sandbox.read_file(workspace_id, fpath)
                lines = content.splitlines()
                patch_lines = [
                    "--- /dev/null",
                    f"+++ b/{fpath}",
                    f"@@ -0,0 +1,{len(lines)} @@",
                ] + [f"+{ln}" for ln in lines[:200]]
                if len(lines) > 200:
                    patch_lines.append(f"... ({len(lines) - 200} more lines)")
                patch = "\n".join(patch_lines)
                adds = len(lines)
                dels = 0
            except Exception:
                patch = f"+++ b/{fpath}\n+ (new file)"
                adds, dels = 1, 0
        elif "D" in status_code:
            status_str = "deleted"
            patch = per_file_patches.get(fpath, f"--- a/{fpath}\n+++ /dev/null\n- (deleted)")
            adds, dels = _count_patch_lines(patch)
            if dels == 0:
                dels = 1
        else:
            status_str = "modified"
            patch = per_file_patches.get(fpath, "")
            adds, dels = _count_patch_lines(patch)

        diff_files.append(
            FileDiff(
                file_path=fpath,
                status=status_str,
                additions=adds,
                deletions=dels,
                patch=patch[:12000],
            )
        )
        total_add += adds
        total_del += dels

    return DiffSummary(
        files_changed=len(diff_files),
        total_additions=total_add,
        total_deletions=total_del,
        files=diff_files,
    )
