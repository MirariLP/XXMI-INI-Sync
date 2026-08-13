#!/usr/bin/env python3
"""Safely synchronize generated XXMI mesh numbers into a customized INI."""

from __future__ import annotations

import argparse
import difflib
import json
import re
import shutil
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable, Sequence


SECTION_RE = re.compile(r"^\s*\[([^]]+)]\s*$")
DRAW_RE = re.compile(r"^(?P<prefix>\s*draw\s*=\s*)(?P<count>\d+)\s*,\s*(?P<start>\d+)(?P<suffix>\s*)$", re.I)
INDEX_RE = re.compile(r"^(?P<prefix>\s*drawindexed\s*=\s*)(?P<count>\d+)\s*,\s*(?P<offset>\d+)\s*,\s*(?P<base>\d+)(?P<suffix>\s*)$", re.I)
VC_RE = re.compile(r"^(?P<prefix>\s*override_vertex_count\s*=\s*)(?P<value>\d+)(?P<suffix>\s*)$", re.I)
STRIDE_RE = re.compile(r"^(?P<prefix>\s*override_byte_stride\s*=\s*)(?P<value>\d+)(?P<suffix>\s*)$", re.I)
COMMENT_RE = re.compile(r"^\s*;\s*(.*?)\s*$")
GENERATED_SECTION_RE = re.compile(r"^TextureOverride(?P<mod>.+?)(?P<group>[A-Za-z0-9_]*?)(?P<kind>Blend|VertexLimitRaise|A|B|C)$", re.I)


class SyncError(RuntimeError):
    pass


@dataclass(frozen=True, order=True)
class Tuple3:
    count: int
    offset: int
    base: int

    @classmethod
    def from_match(cls, match: re.Match[str]) -> "Tuple3":
        return cls(int(match["count"]), int(match["offset"]), int(match["base"]))

    @classmethod
    def parse(cls, value: str) -> "Tuple3":
        parts = [int(item.strip()) for item in value.split(",")]
        if len(parts) != 3:
            raise ValueError(value)
        return cls(*parts)

    def compact(self) -> str:
        return f"{self.count},{self.offset},{self.base}"


@dataclass
class Section:
    name: str
    start: int
    end: int


@dataclass
class Mesh:
    group: str
    section: str
    name: str
    tuple: Tuple3
    line: int


@dataclass
class GroupPlan:
    group: str
    source_meshes: list[Mesh] = field(default_factory=list)
    target_lines: list[tuple[int, Tuple3]] = field(default_factory=list)
    mapping: dict[Tuple3, Tuple3] = field(default_factory=dict)
    confidence: str = ""


@dataclass
class Report:
    source: Path
    target: Path
    changed_lines: int = 0
    groups: list[GroupPlan] = field(default_factory=list)
    target_only: list[Tuple3] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    limits: dict[str, tuple[int, int, int]] = field(default_factory=dict)


def read_text(path: Path) -> tuple[str, str]:
    raw = path.read_bytes()
    newline = "\r\n" if b"\r\n" in raw else "\n"
    for encoding in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return raw.decode(encoding), newline
        except UnicodeDecodeError:
            pass
    raise SyncError(f"Cannot decode {path}")


def sections(lines: Sequence[str]) -> list[Section]:
    found: list[tuple[str, int]] = []
    for index, line in enumerate(lines):
        match = SECTION_RE.match(line)
        if match:
            found.append((match.group(1), index))
    return [Section(name, start, found[i + 1][1] if i + 1 < len(found) else len(lines)) for i, (name, start) in enumerate(found)]


def group_from_section(name: str, mod_name: str) -> str | None:
    prefix = f"TextureOverride{mod_name}"
    if not name.lower().startswith(prefix.lower()):
        return None
    rest = name[len(prefix):]
    for suffix in ("VertexLimitRaise", "Texcoord", "Blend", "IB", "A", "B", "C"):
        if rest.lower().endswith(suffix.lower()):
            group = rest[: -len(suffix)]
            return group or None
    return None


def infer_mod_name(source: Path, source_lines: Sequence[str]) -> str:
    stem = re.sub(r"^disabled\s+", "", source.stem, flags=re.I)
    candidates: list[str] = []
    for section in sections(source_lines):
        match = re.match(r"TextureOverride(.+?)(?:Hair|Body|Tail|Head|Extra)(?:Blend|Texcoord|VertexLimitRaise|IB|A|B)$", section.name, re.I)
        if match:
            candidates.append(match.group(1))
    return Counter(candidates).most_common(1)[0][0] if candidates else stem


def discover(directory: Path, source_arg: str | None, target_arg: str | None) -> tuple[Path, Path]:
    if source_arg:
        source = directory / source_arg
    else:
        disabled = sorted(directory.glob("disabled *.ini"), key=lambda p: p.name.lower())
        plain = sorted((p for p in directory.glob("*.ini") if not p.name.lower().startswith("disabled ")), key=lambda p: p.name.lower())
        pool = disabled or plain
        if len(pool) != 1:
            raise SyncError(f"Source discovery found {len(pool)} candidates; use --source. Candidates: {', '.join(p.name for p in pool) or 'none'}")
        source = pool[0]
    if target_arg:
        target = directory / target_arg
    else:
        source_base = re.sub(r"^disabled\s+", "", source.stem, flags=re.I)
        candidates = sorted(
            (
                path for path in directory.glob("*.ini")
                if path.resolve() != source.resolve()
                and not path.name.lower().startswith("disabled ")
                and source_base.lower() in path.stem.lower()
            ),
            key=lambda path: path.name.lower(),
        )
        exact = [path for path in candidates if path.stem.lower() == source_base.lower()]
        targets = exact or candidates
        if len(targets) != 1:
            raise SyncError(
                f"Target discovery for source base name {source_base!r} found {len(targets)} candidates; "
                f"use --target. Candidates: {', '.join(p.name for p in targets) or 'none'}"
            )
        target = targets[0]
    if not source.is_file() or not target.is_file() or source.resolve() == target.resolve():
        raise SyncError("Source and target must be different existing INI files")
    return source, target


def source_meshes(lines: Sequence[str], mod_name: str) -> dict[str, list[Mesh]]:
    result: dict[str, list[Mesh]] = defaultdict(list)
    for section in sections(lines):
        group = group_from_section(section.name, mod_name)
        if not group or section.name.lower().endswith(("blend", "texcoord", "vertexlimitraise", "ib")):
            continue
        pending: list[str] = []
        for index in range(section.start + 1, section.end):
            comment = COMMENT_RE.match(lines[index])
            if comment and comment.group(1):
                pending.append(comment.group(1))
                continue
            match = INDEX_RE.match(lines[index])
            if match:
                name = pending[-1] if pending else f"{section.name} line {index + 1}"
                # Keep separate draw sections separate. Different index buffers commonly
                # restart offsets at zero (for example HairA and HairB).
                result[section.name].append(Mesh(group, section.name, name, Tuple3.from_match(match), index))
                pending.clear()
            elif lines[index].strip() and not lines[index].lstrip().startswith(";"):
                pending.clear()
    return dict(result)


def target_draws(lines: Sequence[str], mod_name: str) -> dict[str, list[tuple[int, Tuple3]]]:
    result: dict[str, list[tuple[int, Tuple3]]] = defaultdict(list)
    for section in sections(lines):
        group = group_from_section(section.name, mod_name)
        if not group or section.name.lower().endswith(("blend", "texcoord", "vertexlimitraise", "ib")):
            continue
        for index in range(section.start + 1, section.end):
            match = INDEX_RE.match(lines[index])
            if match:
                result[section.name].append((index, Tuple3.from_match(match)))
    return dict(result)


def ordered_unique(values: Iterable[Tuple3]) -> list[Tuple3]:
    # Generated index buffers are laid out by offset. This reconstructs source mesh order
    # even when a customized target repeats tuples in many conditional branches.
    return sorted(set(values), key=lambda value: (value.base, value.offset, value.count))


def load_mapping(path: Path | None) -> dict[str, dict[Tuple3, Tuple3]]:
    if not path:
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    result: dict[str, dict[Tuple3, Tuple3]] = {}
    for group, pairs in data.get("groups", {}).items():
        result[group.lower()] = {Tuple3.parse(old): Tuple3.parse(new) for old, new in pairs.items()}
    return result


def count_signature_mapping(old: list[Tuple3], new: list[Tuple3]) -> dict[Tuple3, Tuple3] | None:
    """Map reordered exports by index-count families, refusing non-unique choices."""
    old_groups: dict[tuple[int, int], list[Tuple3]] = defaultdict(list)
    new_groups: dict[tuple[int, int], list[Tuple3]] = defaultdict(list)
    for value in old:
        old_groups[(value.count, value.base)].append(value)
    for value in new:
        new_groups[(value.count, value.base)].append(value)
    for values in old_groups.values():
        values.sort(key=lambda value: value.offset)
    for values in new_groups.values():
        values.sort(key=lambda value: value.offset)

    result: dict[Tuple3, Tuple3] = {}
    used_new: set[tuple[int, int]] = set()
    unmatched_old: list[tuple[int, int]] = []
    for key, old_values in old_groups.items():
        new_values = new_groups.get(key)
        if new_values is not None and len(old_values) == len(new_values):
            result.update(zip(old_values, new_values))
            used_new.add(key)
        else:
            unmatched_old.append(key)

    unmatched_new = [key for key in new_groups if key not in used_new]
    for old_key in unmatched_old:
        old_values = old_groups[old_key]
        candidates = [
            key for key in unmatched_new
            if key[1] == old_key[1] and len(new_groups[key]) == len(old_values)
        ]
        ranked = sorted((abs(key[0] - old_key[0]), key) for key in candidates)
        if not ranked or (len(ranked) > 1 and ranked[0][0] == ranked[1][0]):
            return None
        chosen = ranked[0][1]
        result.update(zip(old_values, new_groups[chosen]))
        unmatched_new.remove(chosen)
    return result if not unmatched_new and len(result) == len(old) else None


def make_plans(src: dict[str, list[Mesh]], tgt: dict[str, list[tuple[int, Tuple3]]], explicit: dict[str, dict[Tuple3, Tuple3]]) -> tuple[list[GroupPlan], list[Tuple3], list[str]]:
    plans: list[GroupPlan] = []
    target_only: list[Tuple3] = []
    warnings: list[str] = []
    for group, target_lines in tgt.items():
        plan = GroupPlan(group=group, source_meshes=src.get(group, []), target_lines=target_lines)
        old = ordered_unique(value for _, value in target_lines)
        new = [mesh.tuple for mesh in plan.source_meshes]
        supplied = explicit.get(group.lower())
        if supplied:
            plan.mapping = supplied
            plan.confidence = "explicit mapping file"
        elif not new:
            target_only.extend(old)
            plan.confidence = "target-only group (preserved)"
        elif old == new:
            plan.mapping = dict(zip(old, new))
            plan.confidence = "exact tuples"
        elif len(old) == len(new):
            signature_mapping = count_signature_mapping(old, new)
            if not signature_mapping:
                raise SyncError(
                    f"Ambiguous group {group}: source and target each have {len(old)} meshes, but reordered count signatures "
                    "do not produce a unique mapping. No file was changed. Supply --mapping after reviewing the files."
                )
            plan.mapping = signature_mapping
            plan.confidence = "count signatures with per-family order"
        else:
            common = set(old) & set(new)
            unmatched_old = [value for value in old if value not in common]
            unmatched_new = [value for value in new if value not in common]
            if len(unmatched_old) == len(unmatched_new) == 1:
                plan.mapping = {value: value for value in common}
                plan.mapping[unmatched_old[0]] = unmatched_new[0]
                plan.confidence = "exact tuples plus one changed mesh"
            else:
                raise SyncError(
                    f"Ambiguous group {group}: target has {len(old)} unique tuples, source has {len(new)} meshes. "
                    "No file was changed. Supply --mapping after reviewing the files."
                )
        if plan.mapping and set(old) - set(plan.mapping):
            missing = set(old) - set(plan.mapping)
            raise SyncError(f"Mapping for {group} omits target tuples: {', '.join(v.compact() for v in missing)}")
        plans.append(plan)
    for group in src.keys() - tgt.keys():
        warnings.append(f"Source group {group} is absent from target and was not inserted")
    return plans, target_only, warnings


def source_limits(lines: Sequence[str], mod_name: str) -> dict[str, tuple[int, int, int]]:
    result: dict[str, tuple[int, int, int]] = {}
    by_name = {section.name.lower(): section for section in sections(lines)}
    groups: set[str] = set()
    for section in sections(lines):
        group = group_from_section(section.name, mod_name)
        if group:
            groups.add(group)
    for group in groups:
        blend = by_name.get(f"textureoverride{mod_name}{group}blend".lower())
        limit = by_name.get(f"textureoverride{mod_name}{group}vertexlimitraise".lower())
        if not blend or not limit:
            continue
        draw = vertex = stride = None
        for index in range(blend.start, blend.end):
            match = DRAW_RE.match(lines[index])
            if match:
                draw = int(match["count"])
        for index in range(limit.start, limit.end):
            vm, sm = VC_RE.match(lines[index]), STRIDE_RE.match(lines[index])
            vertex = int(vm["value"]) if vm else vertex
            stride = int(sm["value"]) if sm else stride
        if draw is not None and vertex is not None and stride is not None:
            result[group] = (draw, vertex, stride)
    return result


def replace_limits(lines: Sequence[str], mod_name: str, values: dict[str, tuple[int, int, int]]) -> list[str]:
    output = list(lines)
    for group, (draw, vertex, stride) in values.items():
        current_sections = {section.name.lower(): section for section in sections(output)}
        blend = current_sections.get(f"textureoverride{mod_name}{group}blend".lower())
        limit = current_sections.get(f"textureoverride{mod_name}{group}vertexlimitraise".lower())
        if not blend or not limit:  # Target-only layouts remain untouched.
            continue
        for index in range(blend.start, blend.end):
            match = DRAW_RE.match(output[index])
            if match:
                output[index] = f"{match['prefix']}{draw},{match['start']}{match['suffix']}"
        vertex_line = stride_line = None
        for index in range(limit.start + 1, limit.end):
            if VC_RE.match(output[index]):
                vertex_line = index
            if STRIDE_RE.match(output[index]):
                stride_line = index
        inserts: list[str] = []
        if vertex_line is not None:
            match = VC_RE.match(output[vertex_line]); assert match
            output[vertex_line] = f"{match['prefix']}{vertex}{match['suffix']}"
        else:
            inserts.append(f"override_vertex_count = {vertex}")
        if stride_line is not None:
            match = STRIDE_RE.match(output[stride_line]); assert match
            output[stride_line] = f"{match['prefix']}{stride}{match['suffix']}"
        else:
            inserts.append(f"override_byte_stride = {stride}")
        if inserts:
            insert_at = limit.end
            while insert_at > limit.start + 1 and not output[insert_at - 1].strip():
                insert_at -= 1
            output[insert_at:insert_at] = inserts
    return output


def apply_plans(lines: Sequence[str], plans: Sequence[GroupPlan]) -> list[str]:
    output = list(lines)
    replacements: dict[int, Tuple3] = {}
    for plan in plans:
        for line, old in plan.target_lines:
            if old in plan.mapping:
                replacements[line] = plan.mapping[old]
    for line, value in replacements.items():
        match = INDEX_RE.match(output[line]); assert match
        output[line] = f"{match['prefix']}{value.count}, {value.offset}, {value.base}{match['suffix']}"
    return output


def count_changed(old: Sequence[str], new: Sequence[str]) -> int:
    matcher = difflib.SequenceMatcher(a=old, b=new, autojunk=False)
    return sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != "equal")


def verify(lines: Sequence[str], mod_name: str, source_tuples: set[Tuple3], target_only: set[Tuple3], limits: dict[str, tuple[int, int, int]]) -> None:
    all_target = {value for entries in target_draws(lines, mod_name).values() for _, value in entries}
    missing = all_target - source_tuples - target_only
    if missing:
        raise SyncError(f"Post-write verification failed; tuples absent from source: {', '.join(v.compact() for v in sorted(missing))}")
    actual = source_limits(lines, mod_name)
    for group, expected in limits.items():
        if group in actual and actual[group] != expected:
            raise SyncError(f"Post-write verification failed for {group} limits: {actual[group]} != {expected}")


def mapping_template(path: Path, plans: list[GroupPlan]) -> None:
    data = {"groups": {plan.group: {old.compact(): new.compact() for old, new in plan.mapping.items()} for plan in plans if plan.mapping}}
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def print_report(report: Report, apply: bool, backup: Path | None) -> None:
    print(f"Source: {report.source.name}")
    print(f"Target: {report.target.name}")
    print(f"Mode: {'APPLIED' if apply else 'DRY RUN'}")
    print(f"Changed lines: {report.changed_lines}")
    for plan in report.groups:
        print(f"Group {plan.group}: {len(plan.target_lines)} target draws, {len(plan.source_meshes)} source meshes, confidence={plan.confidence}")
    for group, (draw, vertex, stride) in sorted(report.limits.items()):
        print(f"{group} draw/limit: {draw} / {vertex} / {stride}")
    if report.target_only:
        print("Preserved target-only tuples: " + ", ".join(value.compact() for value in sorted(set(report.target_only))))
    for warning in report.warnings:
        print("Warning: " + warning)
    if backup:
        print(f"Backup: {backup.name}")


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Synchronize generated XXMI draw values into a customized INI without replacing its logic.")
    result.add_argument("--directory", type=Path, default=Path.cwd())
    result.add_argument("--source", help="Source filename; otherwise prefer the single disabled *.ini")
    result.add_argument("--target", help="Target filename; otherwise match the non-disabled INI containing the source base name")
    result.add_argument("--apply", action="store_true", help="Write changes (default is a dry run)")
    result.add_argument("--no-backup", action="store_true", help="Do not create a timestamped backup when applying")
    result.add_argument("--mapping", type=Path, help="JSON mapping file for an otherwise ambiguous customization")
    result.add_argument("--write-mapping-template", type=Path, help="Write the inferred mapping as JSON")
    result.add_argument("--diff", action="store_true", help="Print a unified diff")
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        directory = args.directory.resolve()
        source, target = discover(directory, args.source, args.target)
        source_text, _ = read_text(source)
        target_text, newline = read_text(target)
        source_lines = source_text.splitlines()
        target_lines = target_text.splitlines()
        mod_name = infer_mod_name(source, source_lines)
        src_mesh = source_meshes(source_lines, mod_name)
        tgt_draw = target_draws(target_lines, mod_name)
        plans, target_only, warnings = make_plans(src_mesh, tgt_draw, load_mapping(args.mapping))
        limits = source_limits(source_lines, mod_name)
        updated = apply_plans(target_lines, plans)
        updated = replace_limits(updated, mod_name, limits)
        source_tuple_set = {mesh.tuple for meshes in src_mesh.values() for mesh in meshes}
        verify(updated, mod_name, source_tuple_set, set(target_only), limits)
        report = Report(source, target, count_changed(target_lines, updated), plans, target_only, warnings, limits)
        if args.write_mapping_template:
            mapping_template(args.write_mapping_template, plans)
        if args.diff:
            print("\n".join(difflib.unified_diff(target_lines, updated, fromfile=target.name, tofile=target.name, lineterm="")))
        backup = None
        if args.apply and report.changed_lines:
            if not args.no_backup:
                backup = target.with_name(f"{target.name}.{datetime.now():%Y%m%d-%H%M%S}.bak")
                shutil.copy2(target, backup)
            target.write_text(newline.join(updated) + (newline if target_text.endswith(("\n", "\r")) else ""), encoding="utf-8", newline="")
            written, _ = read_text(target)
            verify(written.splitlines(), mod_name, source_tuple_set, set(target_only), limits)
        print_report(report, args.apply, backup)
        return 0
    except (OSError, ValueError, json.JSONDecodeError, SyncError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
