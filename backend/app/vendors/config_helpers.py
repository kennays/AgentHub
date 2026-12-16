"""Reusable building blocks for `VendorConfigStore` implementations.

Every vendor stores memories as Markdown files and skills as `<dir>/SKILL.md` folders; only the
directory layout differs. These helpers own the shared mechanics (ID derivation, parsing,
boundary-checked writes / deletes) so each vendor store only describes *where* things live.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

from app.core.errors import InvalidRequestError
from app.core.fsutil import atomic_write_bytes
from app.core.paths import is_within, resolve_within
from app.core.timeutil import epoch_to_iso
from app.models.ir import IRMemoryItem, IRSkill

_DESCRIPTION_RE = re.compile(r"^description:\s*(.+)$", re.MULTILINE)
_SKILL_NAME_RE = re.compile(r"[^a-zA-Z0-9_-]")


def path_digest(path: Path | str, length: int = 12) -> str:
    return hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:length]


# ---------------------------------------------------------------------------
# Memories
# ---------------------------------------------------------------------------


def memory_item_from_file(
    vendor: str,
    path: Path,
    *,
    id_prefix: str,
    scope: str,
    project_path: str = "",
    writable: bool = True,
) -> IRMemoryItem:
    st = path.stat()
    return IRMemoryItem(
        id=f"{id_prefix}-mem-{path_digest(path)}",
        vendor=vendor,
        scope=scope,
        project_path=project_path,
        title=path.name,
        file_path=str(path),
        content=path.read_text(encoding="utf-8", errors="replace"),
        updated_at=epoch_to_iso(st.st_mtime),
        size_bytes=st.st_size,
        writable=writable,
    )


def write_text_within(root: Path, file_path: str | Path, content: str, *, what: str) -> Path:
    """Boundary-checked atomic write; raises `AccessDeniedError` when `file_path` escapes `root`."""
    target = resolve_within(file_path, root, what=what)
    atomic_write_bytes(target, content.encode("utf-8"))
    return target


def delete_file_within(root: Path, file_path: str | Path) -> bool:
    target = Path(file_path).expanduser()
    if not is_within(target, root) or not target.is_file():
        return False
    target.resolve().unlink()
    return True


# ---------------------------------------------------------------------------
# Skills
# ---------------------------------------------------------------------------


def skill_description(text: str) -> str:
    m = _DESCRIPTION_RE.search(text)
    return m.group(1).strip().strip("\"'") if m else ""


def skill_from_dir(
    vendor: str,
    sdir: Path,
    smd: Path,
    *,
    id_prefix: str,
    scope: str,
    writable: bool = True,
    max_supporting_files: int = 30,
) -> IRSkill:
    txt = smd.read_text(encoding="utf-8", errors="replace")
    others = [
        str(p.relative_to(sdir)).replace("\\", "/")
        for p in sdir.rglob("*")
        if p.is_file() and p.name != "SKILL.md" and ".git" not in p.parts
    ]
    return IRSkill(
        id=f"{id_prefix}-skill-{path_digest(smd)}",
        name=sdir.name,
        vendor=vendor,
        scope=scope,
        description=skill_description(txt),
        dir_path=str(sdir),
        skill_md_path=str(smd),
        content=txt,
        supporting_files=others[:max_supporting_files],
        writable=writable,
    )


def iter_skill_dirs(root: Path) -> list[tuple[Path, Path]]:
    """`[(skill_dir, SKILL.md)]` for every direct child folder of `root` that contains a SKILL.md."""
    if not root.is_dir():
        return []
    out: list[tuple[Path, Path]] = []
    for sdir in sorted(root.iterdir()):
        smd = sdir / "SKILL.md"
        if sdir.is_dir() and smd.is_file():
            out.append((sdir, smd))
    return out


def sanitize_skill_name(name: str) -> str:
    safe_name = _SKILL_NAME_RE.sub("-", name.strip()).strip("-")
    if not safe_name:
        raise InvalidRequestError("Skill 名称无效")
    return safe_name


def resolve_skill_base(scope: str, project_path: str, *, global_dir: Path, project_subdir: str) -> Path:
    """Directory new skills are written to (global store, or `<project>/<project_subdir>`)."""
    if scope == "project" and project_path:
        proj = Path(project_path).expanduser()
        if not proj.is_absolute() or not proj.is_dir():
            raise InvalidRequestError(f"项目级 Skill 需要一个已存在的绝对项目路径（收到 {project_path!r}）")
        return proj.resolve() / project_subdir
    return global_dir


def write_skill(base: Path, safe_name: str, content: str) -> tuple[Path, Path]:
    sdir = base / safe_name
    smd = sdir / "SKILL.md"
    atomic_write_bytes(smd, content.encode("utf-8"))
    return sdir, smd


def delete_skill_dir(skill_md_path: str | Path, allowed_root: Path) -> bool:
    """Remove a `<dir>/SKILL.md` skill folder that lives strictly inside `allowed_root`."""
    target = Path(skill_md_path).expanduser()
    if not target.is_file() or target.name != "SKILL.md":
        return False
    skill_dir = target.resolve().parent
    if not is_within(skill_dir, allowed_root) or skill_dir == allowed_root.resolve():
        return False
    shutil.rmtree(skill_dir)
    return True


# ---------------------------------------------------------------------------
# JSON config documents
# ---------------------------------------------------------------------------


def read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_json_dict(path: Path, data: dict[str, Any]) -> None:
    atomic_write_bytes(path, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def read_json_dict_for_update(path: Path) -> dict[str, Any]:
    """Like `read_json_dict`, but refuses to continue when an existing file cannot be parsed.

    Read-modify-write on a corrupt / half-written config would otherwise silently wipe it.
    """
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except ValueError as exc:
        raise InvalidRequestError(f"配置文件 {path} 不是合法 JSON，已拒绝覆盖写入: {exc}") from exc
    if not isinstance(data, dict):
        raise InvalidRequestError(f"配置文件 {path} 顶层不是 JSON 对象，已拒绝覆盖写入")
    return data
