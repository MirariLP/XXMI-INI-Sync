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

from ini_labels import DrawLabeler


SECTION_RE = re.compile(r"^\s*\[([^]]+)]\s*$")
DRAW_RE = re.compile(r"^(?P<prefix>\s*draw\s*=\s*)(?P<count>\d+)(?P<sep>\s*,\s*)(?P<start>\d+)(?P<suffix>\s*)$", re.I)
INDEX_RE = re.compile(r"^(?P<prefix>\s*drawindexed\s*=\s*)(?P<count>\d+)\s*,\s*(?P<offset>\d+)\s*,\s*(?P<base>\d+)(?P<suffix>\s*)$", re.I)
VC_RE = re.compile(r"^(?P<prefix>\s*override_vertex_count\s*=\s*)(?P<value>\d+)(?P<suffix>\s*)$", re.I)
STRIDE_RE = re.compile(r"^(?P<prefix>\s*override_byte_stride\s*=\s*)(?P<value>\d+)(?P<suffix>\s*)$", re.I)
COMMENT_RE = re.compile(r"^\s*;\s*(.*?)\s*$")
GENERATED_SECTION_RE = re.compile(r"^TextureOverride(?P<mod>.+?)(?P<group>[A-Za-z0-9_]*?)(?P<kind>Blend|VertexLimitRaise|A|B|C)$", re.I)
# "ObjectName (1280)": a mesh name followed by its vertex count, as XXMI writes it.
MESH_COMMENT_RE = re.compile(r"^(?P<name>.*?\S)\s*\((?P<count>\d+)\)$")
MESH_COMMENT_LINE_RE = re.compile(r"^(?P<lead>\s*;\s*)(?P<name>.*?\S)\s*\((?P<count>\d+)\)(?P<trail>\s*)$")
HASH_RE = re.compile(r"^\s*hash\s*=\s*(?P<value>[0-9a-f]+)\s*$", re.I)
MATCH_FIRST_INDEX_RE = re.compile(r"^\s*match_first_index\s*=\s*(?P<value>\d+)\s*$", re.I)
SLOT_RE = re.compile(r"^\s*(?P<slot>ib|vb\d+)\s*=\s*(?:ref\s+)?(?P<resource>Resource\S+)\s*$", re.I)
FILENAME_RE = re.compile(r"^(?P<prefix>\s*filename\s*=\s*)(?P<value>.*?)(?P<suffix>\s*)$", re.I)
FORMAT_RE = re.compile(r"^\s*format\s*=\s*(?P<value>\S+)\s*$", re.I)
RUN_RE = re.compile(r"^\s*run\s*=\s*(?P<name>CommandList\S+)\s*$", re.I)
INDEX_WIDTHS = {"dxgi_format_r32_uint": 4, "dxgi_format_r16_uint": 2}
NON_DRAW_SUFFIXES = ("blend", "texcoord", "vertexlimitraise", "ib")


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

    @property
    def key(self) -> str:
        return mesh_key(self.name)

    @property
    def vertex_count(self) -> int | None:
        match = MESH_COMMENT_RE.match(self.name)
        return int(match["count"]) if match else None


@dataclass
class GroupPlan:
    group: str
    source_meshes: list[Mesh] = field(default_factory=list)
    target_lines: list[tuple[int, Tuple3]] = field(default_factory=list)
    mapping: dict[Tuple3, Tuple3] = field(default_factory=dict)
    confidence: str = ""
    source_section: str = ""


@dataclass
class Report:
    source: Path
    target: Path
    changed_lines: int = 0
    groups: list[GroupPlan] = field(default_factory=list)
    target_only: list[Tuple3] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    limits: dict[str, tuple[int, int, int]] = field(default_factory=dict)
    resource_changes: list[str] = field(default_factory=list)


def mesh_key(text: str) -> str:
    """Normalize a mesh comment ("ObjectName (1280)") to the mesh name ("objectname")."""
    match = MESH_COMMENT_RE.match(text.strip())
    return (match["name"] if match else text).strip().lower()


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


def draw_group(name: str, mod_name: str) -> str | None:
    """Group of a draw section of this mod, or None for any other section.

    Unlike group_from_section this also accepts names without an A/B/C suffix, such as a
    customized "TextureOverrideCharacterLegs" for a generated "TextureOverrideCharacterLegsA".
    """
    prefix = f"TextureOverride{mod_name}"
    if not name.lower().startswith(prefix.lower()) or name.lower().endswith(NON_DRAW_SUFFIXES):
        return None
    return group_from_section(name, mod_name) or name[len(prefix):] or None


def source_meshes(lines: Sequence[str], mod_name: str) -> dict[str, list[Mesh]]:
    result: dict[str, list[Mesh]] = defaultdict(list)
    for section in sections(lines):
        group = draw_group(section.name, mod_name)
        if not group:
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


def command_list_owners(lines: Sequence[str], mod_name: str, source_sections: Iterable[str] = ()) -> dict[str, str]:
    """{CommandList section name (lowercase): the draw section whose draws it holds}.

    Customized INIs often move the draws into "[CommandListCharacterBodyA]" and let
    TextureOverrideCharacterBodyA and its LoD sections all "run = CommandListCharacterBodyA".
    The list then belongs to the runner that exists in the source (or, without one, to the
    first runner in the file); the other runners share the same, synced, draws.
    """
    # Only CommandLists of this INI that draw count; shared lists such as
    # CommandList\ZZMI\SetTextures are run by every section and hold no draws.
    drawing_lists = {
        section.name.lower()
        for section in sections(lines)
        if section.name.lower().startswith("commandlist")
        and any(INDEX_RE.match(lines[index]) for index in range(section.start + 1, section.end))
    }
    runners: dict[str, list[str]] = defaultdict(list)
    for section in sections(lines):
        if not draw_group(section.name, mod_name):
            continue
        for index in range(section.start + 1, section.end):
            match = RUN_RE.match(lines[index])
            if match and match["name"].lower() in drawing_lists and section.name not in runners[match["name"].lower()]:
                runners[match["name"].lower()].append(section.name)
    known = {name.lower() for name in source_sections}
    owners: dict[str, str] = {}
    for command_list, names in runners.items():
        preferred = [name for name in names if name.lower() in known]
        if len(preferred) > 1:
            raise SyncError(
                f"{command_list} is run by {', '.join(preferred)}, which are different source sections; "
                "it cannot be synced from both. No file was changed."
            )
        owners[command_list] = preferred[0] if preferred else names[0]
    return owners


def draw_sections(lines: Sequence[str], mod_name: str, owners: dict[str, str] | None = None) -> list[tuple[str, Section]]:
    """(draw section name, section) for every section holding draws of a draw section:
    the TextureOverride draw sections themselves and the CommandLists they run."""
    if owners is None:
        owners = command_list_owners(lines, mod_name)
    result: list[tuple[str, Section]] = []
    for section in sections(lines):
        if draw_group(section.name, mod_name):
            result.append((section.name, section))
        elif section.name.lower() in owners:
            result.append((owners[section.name.lower()], section))
    return result


def draw_lines(lines: Sequence[str], mod_name: str, owners: dict[str, str] | None = None) -> list[tuple[str, int]]:
    """(draw section, line index) for every drawindexed line, in file order.

    A draw made after "ib = Resource<OtherPart>IB" draws from that part's index buffer, so
    it belongs to the draw section that binds that buffer first (as the importer and XXMI
    Tools treat it). Without such a section it stays where it is.
    """
    found = draw_sections(lines, mod_name, owners)
    own_ib: dict[str, str] = {}
    for name, section in found:
        for index in range(section.start + 1, section.end):
            match = SLOT_RE.match(lines[index])
            if match and match["slot"].lower() == "ib":
                own_ib.setdefault(name, match["resource"].lower())
                break
    owner_of_ib: dict[str, str] = {}
    for name, resource in own_ib.items():
        owner_of_ib.setdefault(resource, name)
    result: list[tuple[str, int]] = []
    for name, section in found:
        current_ib: str | None = None
        for index in range(section.start + 1, section.end):
            match = SLOT_RE.match(lines[index])
            if match and match["slot"].lower() == "ib":
                current_ib = match["resource"].lower()
            elif INDEX_RE.match(lines[index]):
                owner = name
                if current_ib and current_ib != own_ib.get(name):
                    owner = owner_of_ib.get(current_ib, name)
                result.append((owner, index))
    return result


def target_draws(lines: Sequence[str], mod_name: str, owners: dict[str, str] | None = None) -> dict[str, list[tuple[int, Tuple3]]]:
    result: dict[str, list[tuple[int, Tuple3]]] = defaultdict(list)
    for name, index in draw_lines(lines, mod_name, owners):
        match = INDEX_RE.match(lines[index]); assert match
        result[name].append((index, Tuple3.from_match(match)))
    return dict(result)


def target_names(
    lines: Sequence[str],
    mod_name: str,
    known: set[str] | None = None,
    owners: dict[str, str] | None = None,
) -> dict[str, dict[int, str]]:
    """Mesh name for each drawindexed line of the target, read from its comments.

    The names follow the same rules as the importer that named the Blender objects
    (ini_labels.DrawLabeler): the comment directly above a draw, else the part name of the
    if block around it, else the label above the top-level if. A name is used only when it
    is a "; Name (count)" comment of the section or a name known from the source.
    """
    known = known or set()
    owner_of_line = dict((index, name) for name, index in draw_lines(lines, mod_name, owners))
    result: dict[str, dict[int, str]] = defaultdict(dict)
    for _name, section in draw_sections(lines, mod_name, owners):
        labeler = DrawLabeler()
        labeler.start_section()
        mesh_labels: set[str] = set()
        for index in range(section.start + 1, section.end):
            text = lines[index].strip()
            if not text:
                continue
            if text.startswith(";"):
                if MESH_COMMENT_RE.match(text[1:].strip()):
                    mesh_labels.add(mesh_key(text[1:]))
                labeler.comment(text[1:].strip())
                continue
            labeler.code_line()
            if labeler.conditional(text):
                continue
            if "=" not in text:
                continue
            key = re.sub(r"^(?:(?:global|persist|local)\s+)+", "", text.split("=", 1)[0].strip(), flags=re.I).lower()
            if key != "drawindexed":
                labeler.statement()
            elif INDEX_RE.match(lines[index]):
                name = mesh_key(labeler.draw())
                if name and (name in known or name in mesh_labels):
                    result[owner_of_line[index]][index] = name
    return dict(result)


def section_identity(lines: Sequence[str]) -> dict[str, tuple[str, str]]:
    """(hash, match_first_index) of every section that declares a hash."""
    result: dict[str, tuple[str, str]] = {}
    for section in sections(lines):
        hash_value = first_index = None
        for index in range(section.start + 1, section.end):
            hm, fm = HASH_RE.match(lines[index]), MATCH_FIRST_INDEX_RE.match(lines[index])
            if hm and hash_value is None:
                hash_value = hm["value"].lower()
            if fm and first_index is None:
                first_index = fm["value"]
        if hash_value:
            result[section.name] = (hash_value, first_index or "0")
    return result


def pair_sections(source_lines: Sequence[str], target_lines: Sequence[str], src: dict[str, list[Mesh]], tgt: dict[str, list[tuple[int, Tuple3]]]) -> dict[str, str]:
    """Pair each target draw section with the source draw section it should be synced from.

    Sections pair by name first. A target section whose name does not exist in the source
    (for example "...Legs" against a re-exported "...LegsA") pairs with the one unpaired
    source section that has the same hash and match_first_index.
    """
    pairs: dict[str, str] = {}
    by_lower = {name.lower(): name for name in src}
    for name in tgt:
        if name.lower() in by_lower:
            pairs[name] = by_lower[name.lower()]
    source_ids = section_identity(source_lines)
    target_ids = section_identity(target_lines)
    for name in tgt:
        if name in pairs or name not in target_ids:
            continue
        taken = set(pairs.values())
        candidates = [s for s in src if s not in taken and source_ids.get(s) == target_ids[name]]
        if len(candidates) == 1:
            pairs[name] = candidates[0]
    return pairs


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
    guessed: dict[Tuple3, Tuple3] = {}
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
        guessed.update(zip(old_values, new_groups[chosen]))
        unmatched_new.remove(chosen)
    if not order_preserved(guessed):
        return None
    result.update(guessed)
    return result if not unmatched_new and len(result) == len(old) else None


def order_preserved(mapping: dict[Tuple3, Tuple3]) -> bool:
    """True when the mapped meshes keep their relative position in the index buffer.

    Meshes whose index count changed are paired by nearest count, which is a guess. A
    re-export keeps those meshes in the same relative order, so a guess that reorders them
    has paired the wrong meshes (for example ObjectA with ObjectB).
    """
    ordered = sorted(mapping, key=lambda value: (value.base, value.offset))
    positions = [(mapping[value].base, mapping[value].offset) for value in ordered]
    return positions == sorted(positions)


def name_mapping(target_lines: Sequence[tuple[int, Tuple3]], line_names: dict[int, str], meshes: Sequence[Mesh]) -> dict[Tuple3, Tuple3]:
    """Map target tuples to source tuples through the mesh names both INIs carry.

    A name is used when it labels exactly one source mesh and exactly one distinct target
    tuple. A name that labels several distinct target tuples (the same mesh in several
    variants, such as "if $variant == 0" and "else if $variant == 1") pairs with Blender's
    duplicates of that name: in file order, the first tuple with "Name", the next with
    "Name.001", then "Name.002" and so on. That needs exactly as many source meshes in the
    family as distinct target tuples. A tuple that carries more than one name is never
    used. Everything else is left to the count-based matching.
    """
    source_by_name: dict[str, list[Tuple3]] = defaultdict(list)
    for mesh in meshes:
        source_by_name[mesh.key].append(mesh.tuple)
    names_of: dict[Tuple3, set[str]] = defaultdict(set)
    tuples_of: dict[str, list[Tuple3]] = defaultdict(list)
    for line, value in sorted(target_lines):
        name = line_names.get(line)
        if name:
            names_of[value].add(name)
            if value not in tuples_of[name]:
                tuples_of[name].append(value)
    result: dict[Tuple3, Tuple3] = {}
    for name, values in tuples_of.items():
        if any(len(names_of[value]) != 1 for value in values):
            continue
        if len(values) == 1 and len(source_by_name.get(name, [])) == 1:
            result[values[0]] = source_by_name[name][0]
            continue
        family = blender_duplicates(name, source_by_name)
        if len(values) > 1 and family is not None and len(family) == len(values):
            result.update(zip(values, family))
    return result


BLENDER_SUFFIX_RE = re.compile(r"^(?P<base>.*?)\.(?P<number>\d{3,})$")


def blender_duplicates(name: str, source_by_name: dict[str, list[Tuple3]]) -> list[Tuple3] | None:
    """Source tuples of "name", "name.001", "name.002", ... in Blender's numbering order,
    or None when the name itself carries a suffix or one of them labels several meshes."""
    if BLENDER_SUFFIX_RE.match(name):
        return None
    family: list[tuple[int, list[Tuple3]]] = []
    for key, values in source_by_name.items():
        match = BLENDER_SUFFIX_RE.match(key)
        if key == name:
            family.append((0, values))
        elif match and match["base"] == name:
            family.append((int(match["number"]), values))
    if any(len(values) != 1 for _, values in family):
        return None
    return [values[0] for _, values in sorted(family)]


def residual_mapping(group: str, old: list[Tuple3], new: list[Tuple3]) -> tuple[dict[Tuple3, Tuple3], str]:
    """Match the target tuples that names could not, using tuples and index counts."""
    if not old:
        return {}, ""
    if old == new:
        return dict(zip(old, new)), "exact tuples"
    if len(old) == len(new):
        signature_mapping = count_signature_mapping(old, new)
        if not signature_mapping:
            raise SyncError(
                f"Ambiguous group {group}: source and target each have {len(old)} meshes, but reordered count signatures "
                "do not produce a unique, order-preserving mapping. No file was changed. "
                "Add the generated '; Name (count)' comments to the target draws or supply --mapping."
            )
        return signature_mapping, "count signatures with per-family order"
    common = set(old) & set(new)
    unmatched_old = [value for value in old if value not in common]
    unmatched_new = [value for value in new if value not in common]
    if len(unmatched_old) == len(unmatched_new) == 1:
        mapping = {value: value for value in common}
        mapping[unmatched_old[0]] = unmatched_new[0]
        return mapping, "exact tuples plus one changed mesh"
    raise SyncError(
        f"Ambiguous group {group}: target has {len(old)} unique tuples, source has {len(new)} meshes. "
        "No file was changed. Supply --mapping after reviewing the files."
    )


def make_plans(
    src: dict[str, list[Mesh]],
    tgt: dict[str, list[tuple[int, Tuple3]]],
    explicit: dict[str, dict[Tuple3, Tuple3]],
    names: dict[str, dict[int, str]] | None = None,
    pairs: dict[str, str] | None = None,
) -> tuple[list[GroupPlan], list[Tuple3], list[str]]:
    names = names or {}
    if pairs is None:
        pairs = {group: group for group in tgt if group in src}
    plans: list[GroupPlan] = []
    target_only: list[Tuple3] = []
    warnings: list[str] = []
    for group, target_lines in tgt.items():
        source_section = pairs.get(group, "")
        plan = GroupPlan(group=group, source_meshes=src.get(source_section, []), target_lines=target_lines, source_section=source_section)
        old = ordered_unique(value for _, value in target_lines)
        new = [mesh.tuple for mesh in plan.source_meshes]
        supplied = explicit.get(group.lower())
        if supplied:
            plan.mapping = supplied
            plan.confidence = "explicit mapping file"
        elif not new:
            target_only.extend(old)
            plan.confidence = "target-only group (preserved)"
        else:
            named = name_mapping(target_lines, names.get(group, {}), plan.source_meshes)
            used = set(named.values())
            rest, how = residual_mapping(group, [v for v in old if v not in named], [v for v in new if v not in used])
            plan.mapping = {**named, **rest}
            if named and how:
                plan.confidence = f"mesh names for {len(named)}, {how} for {len(rest)}"
            elif named:
                plan.confidence = "mesh names"
            else:
                plan.confidence = how
        if plan.mapping and set(old) - set(plan.mapping):
            missing = set(old) - set(plan.mapping)
            raise SyncError(f"Mapping for {group} omits target tuples: {', '.join(v.compact() for v in missing)}")
        plans.append(plan)
    for group in sorted(src.keys() - set(pairs.values())):
        warnings.append(f"Source group {group} has no matching section in the target and was not synced")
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


def limit_sections(lines: Sequence[str], mod_name: str, group: str) -> tuple[list[Section], list[Section]]:
    """The sections that carry a component's vertex count in a target INI.

    Returns (skinning sections, vertex-limit sections). Skinning sections are
    TextureOverride<Mod><Group>Blend, its LoD variants (TextureOverride<Mod>LoD<Group>Blend,
    ...LoD2...) and the CommandLists they run, whose "draw = N, 0" skins the first N vertices.
    Vertex-limit sections are TextureOverride<Mod><Group>VertexLimitRaise and its LoD
    variants. LoD sections draw the same replacement buffers, so they need the same count.
    """
    all_sections = sections(lines)
    by_name = {section.name.lower(): section for section in all_sections}
    lod = r"(?:LoD\d*)?"
    blend_re = re.compile(rf"^TextureOverride{re.escape(mod_name)}{lod}{re.escape(group)}Blend$", re.I)
    limit_re = re.compile(rf"^TextureOverride{re.escape(mod_name)}{lod}{re.escape(group)}VertexLimitRaise$", re.I)
    blends = [section for section in all_sections if blend_re.match(section.name)]
    limits = [section for section in all_sections if limit_re.match(section.name)]
    seen = {section.name.lower() for section in blends}
    for section in list(blends):
        for index in range(section.start + 1, section.end):
            match = RUN_RE.match(lines[index])
            name = match["name"].lower() if match else ""
            if name in by_name and name not in seen:
                seen.add(name)
                blends.append(by_name[name])
    return blends, limits


def replace_limits(lines: Sequence[str], mod_name: str, values: dict[str, tuple[int, int, int]]) -> list[str]:
    output = list(lines)
    for group, (draw, vertex, stride) in values.items():
        blends, limits = limit_sections(output, mod_name, group)
        base_name = f"textureoverride{mod_name}{group}vertexlimitraise".lower()
        if not any(section.name.lower() == base_name for section in limits):
            continue  # Target-only layouts remain untouched.
        for section in blends:
            for index in range(section.start, section.end):
                match = DRAW_RE.match(output[index])
                if match:
                    output[index] = f"{match['prefix']}{draw}{match['sep']}{match['start']}{match['suffix']}"
        # LoD limit sections: update the values they set. Lines are only added to the
        # base section (below), so the positions found above stay valid.
        for section in limits:
            if section.name.lower() == base_name:
                continue
            for index in range(section.start + 1, section.end):
                vm, sm = VC_RE.match(output[index]), STRIDE_RE.match(output[index])
                if vm:
                    output[index] = f"{vm['prefix']}{vertex}{vm['suffix']}"
                if sm:
                    output[index] = f"{sm['prefix']}{stride}{sm['suffix']}"
        limit = next(section for section in sections(output) if section.name.lower() == base_name)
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


def update_comment_counts(
    lines: Sequence[str],
    src: dict[str, list[Mesh]],
    pairs: dict[str, str],
    owners: dict[str, str] | None = None,
) -> list[str]:
    """Refresh the vertex count in "; Name (count)" comments of paired target sections.

    Run after the draws are updated. A comment takes the count of the source mesh its
    next draw now uses, when that mesh carries the comment's name or a Blender duplicate
    of it ("ObjectName.001" for the second "; ObjectName"). Otherwise the count of the one
    source mesh with that name is used.
    """
    output = list(lines)
    owners = owners or {}
    for section in sections(output):
        name = owners.get(section.name.lower(), section.name)
        meshes = src.get(pairs.get(name, ""), [])
        by_name: dict[str, list[int]] = defaultdict(list)
        by_tuple: dict[Tuple3, Mesh] = {}
        for mesh in meshes:
            if mesh.vertex_count is not None:
                by_name[mesh.key].append(mesh.vertex_count)
                by_tuple.setdefault(mesh.tuple, mesh)
        for index in range(section.start + 1, section.end):
            match = MESH_COMMENT_LINE_RE.match(output[index])
            if not match:
                continue
            key = mesh_key(match["name"])
            count = None
            for following in range(index + 1, section.end):
                if MESH_COMMENT_LINE_RE.match(output[following]):
                    break
                draw = INDEX_RE.match(output[following])
                if draw:
                    mesh = by_tuple.get(Tuple3.from_match(draw))
                    suffix = BLENDER_SUFFIX_RE.match(mesh.key) if mesh else None
                    if mesh and (mesh.key == key or (suffix and suffix["base"] == key)):
                        count = mesh.vertex_count
                    break
            if count is None:
                counts = by_name.get(key, [])
                count = counts[0] if len(counts) == 1 else None
            if count is not None and int(match["count"]) != count:
                output[index] = f"{match['lead']}{match['name']} ({count}){match['trail']}"
    return output


def section_slots(lines: Sequence[str], owners: dict[str, str] | None = None) -> dict[str, dict[str, set[str]]]:
    """Buffer resources bound to ib/vbN in each section: {section: {slot: {resource}}}.

    Bindings in a CommandList listed in ``owners`` also count for the section owning it.
    """
    owners = owners or {}
    result: dict[str, dict[str, set[str]]] = {}
    for section in sections(lines):
        slots: dict[str, set[str]] = defaultdict(set)
        for index in range(section.start + 1, section.end):
            match = SLOT_RE.match(lines[index])
            if match:
                slots[match["slot"].lower()].add(match["resource"])
        if not slots:
            continue
        names = [section.name]
        if section.name.lower() in owners:
            names.append(owners[section.name.lower()])
        for name in names:
            merged = result.setdefault(name, {})
            for slot, resources in slots.items():
                merged.setdefault(slot, set()).update(resources)
    return result


def resource_files(lines: Sequence[str]) -> dict[str, tuple[str, str | None, int]]:
    """{resource name (lowercase): (filename, format, line index of filename)}."""
    result: dict[str, tuple[str, str | None, int]] = {}
    for section in sections(lines):
        filename = file_line = fmt = None
        for index in range(section.start + 1, section.end):
            fm, km = FILENAME_RE.match(lines[index]), FORMAT_RE.match(lines[index])
            if fm and filename is None:
                filename, file_line = fm["value"], index
            if km and fmt is None:
                fmt = km["value"]
        if filename is not None and file_line is not None:
            result[section.name.lower()] = (filename, fmt, file_line)
    return result


def sync_resource_files(
    source_lines: Sequence[str],
    target_lines: Sequence[str],
    pairs: dict[str, str],
    owners: dict[str, str] | None = None,
) -> tuple[list[str], list[str]]:
    """Point target buffer resources at the files the source export now uses.

    For every target section with a source counterpart (paired draw sections, and Blend,
    Texcoord and other sections of the same name), the resource bound to each ib/vbN slot
    must load the same file as the source's. A re-export that renames "Legs.ib" to
    "LegsA.ib" would otherwise leave the target drawing new numbers from the stale file.
    """
    output = list(target_lines)
    source_slots, target_slots = section_slots(source_lines), section_slots(target_lines, owners)
    source_files, target_files = resource_files(source_lines), resource_files(target_lines)
    source_by_lower = {name.lower(): name for name in source_slots}
    wanted: dict[str, str] = {}
    for name, slots in target_slots.items():
        counterpart = pairs.get(name) or source_by_lower.get(name.lower())
        if not counterpart or counterpart not in source_slots:
            continue
        for slot, resources in slots.items():
            source_resources = source_slots[counterpart].get(slot, set())
            if len(resources) != 1 or len(source_resources) != 1:
                continue  # Conditional or missing bindings are customizations; leave them.
            target_resource, source_resource = next(iter(resources)).lower(), next(iter(source_resources)).lower()
            if target_resource not in target_files or source_resource not in source_files:
                continue
            new_file = source_files[source_resource][0]
            if target_files[target_resource][0].replace("\\", "/").lower() == new_file.replace("\\", "/").lower():
                continue
            if wanted.get(target_resource, new_file) != new_file:
                raise SyncError(f"{target_resource} would need to load both {wanted[target_resource]} and {new_file}. No file was changed.")
            wanted[target_resource] = new_file
    changes: list[str] = []
    for resource, new_file in sorted(wanted.items()):
        old_file, _, index = target_files[resource]
        match = FILENAME_RE.match(output[index]); assert match
        output[index] = f"{match['prefix']}{new_file}{match['suffix']}"
        changes.append(f"{old_file} -> {new_file}")
    return output, changes


def check_index_buffers(
    target_lines: Sequence[str],
    directory: Path,
    src: dict[str, list[Mesh]],
    pairs: dict[str, str],
    mod_name: str,
    owners: dict[str, str] | None = None,
) -> None:
    """Check the draws of every synced section against the index buffer file on disk.

    The source's last mesh must end exactly at the end of the file (otherwise the export and
    the file disagree), and no target draw may read past it.
    """
    files = resource_files(target_lines)
    slots = section_slots(target_lines, owners)
    draws = target_draws(target_lines, mod_name, owners)
    problems: list[str] = []
    for name, entries in draws.items():
        meshes = src.get(pairs.get(name, ""), [])
        resources = slots.get(name, {}).get("ib", set())
        if not meshes or len(resources) != 1:
            continue
        resource = next(iter(resources)).lower()
        if resource not in files:
            continue
        filename, fmt, _ = files[resource]
        width = INDEX_WIDTHS.get((fmt or "").lower())
        if not width:
            continue
        path = directory / filename.replace("\\", "/")
        if not path.is_file():
            problems.append(f"{name} loads {filename}, which does not exist")
            continue
        indices = path.stat().st_size // width
        source_end = max(mesh.tuple.offset + mesh.tuple.count for mesh in meshes)
        target_end = max(value.offset + value.count for _, value in entries)
        if source_end != indices:
            problems.append(f"{name}: the source meshes end at index {source_end}, but {filename} holds {indices} indices")
        if target_end > indices:
            problems.append(f"{name}: a draw reads up to index {target_end}, past the end of {filename} ({indices} indices)")
    if problems:
        raise SyncError("Index buffer check failed; no file was changed.\n  " + "\n  ".join(problems))


def count_changed(old: Sequence[str], new: Sequence[str]) -> int:
    matcher = difflib.SequenceMatcher(a=old, b=new, autojunk=False)
    return sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != "equal")


def verify(
    lines: Sequence[str],
    mod_name: str,
    source_tuples: set[Tuple3],
    target_only: set[Tuple3],
    limits: dict[str, tuple[int, int, int]],
    owners: dict[str, str] | None = None,
) -> None:
    all_target = {value for entries in target_draws(lines, mod_name, owners).values() for _, value in entries}
    missing = all_target - source_tuples - target_only
    if missing:
        raise SyncError(f"Post-write verification failed; tuples absent from source: {', '.join(v.compact() for v in sorted(missing))}")
    for group, (draw, vertex, stride) in limits.items():
        blends, limit_list = limit_sections(lines, mod_name, group)
        if not any(section.name.lower() == f"textureoverride{mod_name}{group}vertexlimitraise".lower() for section in limit_list):
            continue
        stale: list[str] = []
        for section in blends:
            for index in range(section.start, section.end):
                match = DRAW_RE.match(lines[index])
                if match and int(match["count"]) != draw:
                    stale.append(f"[{section.name}] draw = {match['count']}")
        for section in limit_list:
            for index in range(section.start + 1, section.end):
                vm, sm = VC_RE.match(lines[index]), STRIDE_RE.match(lines[index])
                if vm and int(vm["value"]) != vertex:
                    stale.append(f"[{section.name}] override_vertex_count = {vm['value']}")
                if sm and int(sm["value"]) != stride:
                    stale.append(f"[{section.name}] override_byte_stride = {sm['value']}")
        if stale:
            raise SyncError(
                f"Post-write verification failed for {group} limits (expected draw/vertex count {draw}/{vertex}, "
                f"stride {stride}): {'; '.join(stale)}"
            )


def mapping_template(path: Path, plans: list[GroupPlan]) -> None:
    data = {"groups": {plan.group: {old.compact(): new.compact() for old, new in plan.mapping.items()} for plan in plans if plan.mapping}}
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def print_report(report: Report, apply: bool, backup: Path | None) -> None:
    print(f"Source: {report.source.name}")
    print(f"Target: {report.target.name}")
    print(f"Mode: {'APPLIED' if apply else 'DRY RUN'}")
    print(f"Changed lines: {report.changed_lines}")
    for plan in report.groups:
        paired = f" <- {plan.source_section}" if plan.source_section and plan.source_section != plan.group else ""
        print(f"Group {plan.group}{paired}: {len(plan.target_lines)} target draws, {len(plan.source_meshes)} source meshes, confidence={plan.confidence}")
    for group, (draw, vertex, stride) in sorted(report.limits.items()):
        print(f"{group} draw/limit: {draw} / {vertex} / {stride}")
    for change in report.resource_changes:
        print(f"Resource file: {change}")
    if report.target_only:
        print("Preserved target-only tuples: " + ", ".join(value.compact() for value in sorted(set(report.target_only))))
    for warning in report.warnings:
        print("Warning: " + warning)
    if backup:
        print(f"Backup: {backup.name}")


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description=(
            "Synchronize generated XXMI draw values into a customized INI without\n"
            "replacing its logic. Without --apply this is a dry run and nothing is written."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  dry run with a diff, files found automatically:\n"
            '    python xxmi_ini_sync.py --directory "C:\\...\\Mods\\Character" --diff\n'
            "  write the changes (a timestamped .bak backup is made first):\n"
            '    python xxmi_ini_sync.py --directory "C:\\...\\Mods\\Character" --apply\n'
            "  name both files explicitly:\n"
            '    python xxmi_ini_sync.py --directory . --source "disabled Character.ini" --target "CharacterCustom.ini" --apply\n'
            "\n"
            "exit code 0 means success; 2 means the run failed and the target was not written."
        ),
    )
    result.add_argument(
        "--directory",
        type=Path,
        default=Path.cwd(),
        metavar="FOLDER",
        help="Mod folder containing the source and target INI (default: the current folder)",
    )
    result.add_argument("--source", metavar="FILE", help="Freshly generated INI the numbers come from; default: the single disabled *.ini")
    result.add_argument("--target", metavar="FILE", help="Customized INI to update; default: the non-disabled INI containing the source base name")
    result.add_argument("--apply", action="store_true", help="Write changes (default is a dry run)")
    result.add_argument("--no-backup", action="store_true", help="Do not create a timestamped backup when applying")
    result.add_argument("--mapping", type=Path, metavar="FILE.json", help="JSON mapping file for an otherwise ambiguous customization")
    result.add_argument(
        "--write-mapping-template",
        type=Path,
        metavar="FILE.json",
        help="After a successful run, write the mapping that was used as JSON",
    )
    result.add_argument("--diff", action="store_true", help="Print the changes as a unified diff")
    result.add_argument(
        "--allow-unsynced",
        action="store_true",
        help="Proceed even when a source draw section has no matching target section (it is then left unsynced)",
    )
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
        owners = command_list_owners(target_lines, mod_name, src_mesh)
        tgt_draw = target_draws(target_lines, mod_name, owners)
        pairs = pair_sections(source_lines, target_lines, src_mesh, tgt_draw)
        known_names = {mesh.key for meshes in src_mesh.values() for mesh in meshes}
        names = target_names(target_lines, mod_name, known_names, owners)
        plans, target_only, warnings = make_plans(src_mesh, tgt_draw, load_mapping(args.mapping), names, pairs)
        if warnings and not args.allow_unsynced:
            raise SyncError(
                "; ".join(warnings) + ". No file was changed. A half-synced INI breaks the mod: add the section to the "
                "target, or pass --allow-unsynced if leaving it out is intended."
            )
        limits = source_limits(source_lines, mod_name)
        updated = apply_plans(target_lines, plans)
        updated = replace_limits(updated, mod_name, limits)
        updated = update_comment_counts(updated, src_mesh, pairs, owners)
        updated, resource_changes = sync_resource_files(source_lines, updated, pairs, owners)
        source_tuple_set = {mesh.tuple for meshes in src_mesh.values() for mesh in meshes}
        verify(updated, mod_name, source_tuple_set, set(target_only), limits, owners)
        check_index_buffers(updated, target.parent, src_mesh, pairs, mod_name, owners)
        report = Report(source, target, count_changed(target_lines, updated), plans, target_only, warnings, limits, resource_changes)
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
            verify(written.splitlines(), mod_name, source_tuple_set, set(target_only), limits, owners)
        print_report(report, args.apply, backup)
        return 0
    except (OSError, ValueError, json.JSONDecodeError, SyncError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
