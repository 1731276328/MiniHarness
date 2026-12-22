"""Progressive SKILL.md metadata scanner and on-demand full document loader (Phase 4)."""

from __future__ import annotations

from pathlib import Path

from harness.skills.models import SkillDocument, SkillMetadata


def _parse_frontmatter(raw_text: str) -> tuple[dict[str, str], str]:
    """Parse lightweight YAML-style ``---`` frontmatter without external dependencies."""
    lines = raw_text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, raw_text.strip()

    meta: dict[str, str] = {}
    end_idx = -1
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
        if ":" in lines[idx]:
            key, val = lines[idx].split(":", 1)
            meta[key.strip().lower()] = val.strip()

    if end_idx == -1:
        return {}, raw_text.strip()

    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


def _split_csv_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    cleaned = raw.strip().strip("[]")
    return [item.strip().strip("'\"") for item in cleaned.split(",") if item.strip()]


class SkillLoader:
    """Progressive loader for filesystem-based ``skills/<name>/SKILL.md`` directories.

    - Tier 1 (``scan_metadata``): reads only compact frontmatter & script names.
    - Tier 2 (``load_document``): reads full Markdown instructions on demand.
    """

    def __init__(self, skills_root: Path | str) -> None:
        self.skills_root = Path(skills_root)

    def scan_metadata(self) -> list[SkillMetadata]:
        """Scan ``skills_root`` and load ONLY Tier-1 metadata (no full instructions in memory)."""
        if not self.skills_root.is_dir():
            return []

        results: list[SkillMetadata] = []
        for skill_dir in sorted(self.skills_root.iterdir()):
            if not skill_dir.is_dir():
                continue
            skill_md = skill_dir / "SKILL.md"
            if not skill_md.is_file():
                continue

            raw = skill_md.read_text(encoding="utf-8")
            fm, _ = _parse_frontmatter(raw)
            name = fm.get("name") or skill_dir.name
            description = fm.get("description") or f"Skill '{name}'."
            domain = fm.get("domain") or "general"
            use_cases = _split_csv_list(fm.get("use_cases"))
            required_tools = _split_csv_list(fm.get("required_tools"))

            scripts_dir = skill_dir / "scripts"
            scripts: list[str] = []
            if scripts_dir.is_dir():
                scripts = sorted(
                    str(p.relative_to(skill_dir).as_posix())
                    for p in scripts_dir.iterdir()
                    if p.is_file() and not p.name.startswith(".")
                )

            results.append(
                SkillMetadata(
                    name=name,
                    description=description,
                    domain=domain,
                    use_cases=use_cases,
                    required_tools=required_tools,
                    skill_path=str(skill_md.resolve()),
                    scripts=scripts,
                )
            )
        return results

    def load_document(self, metadata: SkillMetadata) -> SkillDocument:
        """Load full Tier-2 instructions and Tier-3 script paths for a chosen skill."""
        if not metadata.skill_path:
            # Synthetic/in-memory skill fallback
            body = (
                f"# {metadata.name}\n\n"
                f"Domain: {metadata.domain}\n"
                f"Description: {metadata.description}\n"
                f"Use cases: {', '.join(metadata.use_cases)}\n"
                f"Required tools: {', '.join(metadata.required_tools)}\n"
            )
            return SkillDocument(metadata=metadata, instructions=body, script_paths=[])

        skill_md = Path(metadata.skill_path)
        raw = skill_md.read_text(encoding="utf-8")
        _, body = _parse_frontmatter(raw)
        script_paths = [skill_md.parent / rel for rel in metadata.scripts]
        return SkillDocument(
            metadata=metadata,
            instructions=body,
            script_paths=script_paths,
        )
