# How XXMI INI Sync works

This explains how `xxmi_ini_sync.py` finds and pairs meshes and what it checks. For how to use it, see [README.md](README.md).

The tool is tested only with Zenless Zone Zero (ZZMI) mods exported by XXMI Tools. These assumptions come from that layout and are why other games probably won't work:

- Section names follow `TextureOverride<Mod><Component><Part>`, with `Blend`, `Texcoord`, `VertexLimitRaise` and `IB` sections per component and `A`/`B`/`C` draw sections.
- The skinning pass is a `draw = N, 0` in the `Blend` section, and the vertex limit is `override_vertex_count` in `VertexLimitRaise`.
- LoD sections are named `...LoD<Component>...` and `...LoD2<Component>...`.
- Each draw has a generated `; ObjectName (count)` comment.

Terms used here:

- **Source**: the freshly generated INI (`disabled Character.ini`). Its draws are always plain: one `; ObjectName (count)` comment and one `drawindexed = count, offset, base` per mesh.
- **Target**: the customized INI that is updated.
- **Draw section**: a `[TextureOverride<Mod><Part>]` section with draws, such as `TextureOverrideCharacterBodyA` or `TextureOverrideCharacterHairB`.
- **Tuple**: the three numbers of a `drawindexed` line.

## 1. Reading the target

### Draws in sections and CommandLists

Draws are read from every draw section. Customized INIs often move them into a CommandList so that a section and its LoD sections share one set of draws:

```ini
[TextureOverrideCharacterBodyA]
run = CommandListCharacterBodyA

[TextureOverrideCharacterLoDBodyA]
run = CommandListCharacterBodyA

[CommandListCharacterBodyA]
drawindexed = ...
```

A CommandList that contains draws and is run by a draw section counts as part of that section. When several sections run it, it belongs to the one that also exists in the source (here `TextureOverrideCharacterBodyA`). The other runners keep running the same, now updated, list. If two different source sections run the same list, the run stops, because the list cannot follow both.

Lists without draws, such as `CommandList\ZZMI\SetTextures`, are ignored.

### Mesh names

The name of a target draw comes from the `; ObjectName (count)` comment above it, or above the `if` block that wraps it. A name applies until the next name, the end of the `if` block it stands above, or, outside an `if`, the draw directly below it. Comments that don't look like mesh names, and aren't names known from the source, are ignored.

## 2. Pairing sections

Each target draw section is synced from one source section, because every section has its own index buffer, and offsets restart at zero in each (for example `HairA` and `HairB`).

1. **By name:** `TextureOverrideCharacterBodyA` pairs with the source section of the same name.
2. **By hash:** a target section whose name is not in the source pairs with the one unpaired source section that has the same `hash` and `match_first_index`. This covers a customized `TextureOverrideCharacterLegs` against a re-exported `TextureOverrideCharacterLegsA`.

A source section that pairs with nothing stops the run (unless `--allow-unsynced` is given), because a half-synced INI breaks the mod. Target sections without a source counterpart are kept unchanged.

## 3. Pairing meshes inside a section

Every distinct target tuple needs exactly one new source tuple. Equal tuples in several conditional branches are the same mesh and are updated together. A mapping file (`--mapping`) replaces this whole step for the sections it lists.

### By name

- A name that labels one target tuple and one source mesh pairs the two.
- A name that labels several target tuples is the same object in several variants (for example under `if $variant == 0` and `else if $variant == 1`). In the source, Blender has numbered the copies `ObjectName`, `ObjectName.001`, `ObjectName.002`, and the XXMI importer creates them from top to bottom. So the first target tuple pairs with `ObjectName`, the next with `ObjectName.001`, and so on. This needs exactly as many numbered copies in the source as distinct tuples in the target; otherwise the name is not used.
- A tuple that carries two different names is never paired by name.

### By index count

Tuples without a usable name are paired by their index count (the first number):

- Counts that did not change pair first, in the order they appear.
- Counts that changed pair only when the counts and their frequency give exactly one one-to-one match, and that match keeps the meshes in their order in the index buffer. A re-export keeps the order, so a match that would reorder meshes is a wrong guess and the run stops.

When neither names nor counts give a unique answer, the run stops and asks for the comments or a mapping file.

## 4. Writing

- **Draws:** each target tuple is replaced with its paired source tuple. Conditions, toggles and everything around the draws stay as they are.
- **Vertex counts of a component:** for every component in the source (for example `Body`), the source's vertex count is written to:
  - `override_vertex_count` and `override_byte_stride` in `TextureOverride<Mod><Component>VertexLimitRaise` and its LoD variants (`...LoD<Component>VertexLimitRaise`, `...LoD2<Component>VertexLimitRaise`). The values are added to the base section when they are missing.
  - The skinning pass `draw = N, 0` in `TextureOverride<Mod><Component>Blend`, its LoD variants, and the CommandLists they run. Vertices past `N` are not skinned and don't render, so this must equal the vertex count.

  LoD sections draw the same replacement buffers as the base section, so they get the same values.
- **Buffer files:** when the source binds a paired section's `ib` or `vbN` slot to a different file than the target does, the target resource's `filename` follows. Conditional or multiple bindings are customizations and are left alone.
- **Comments:** the count in each `; ObjectName (count)` comment is taken from the source mesh its draw now uses, as long as that mesh has the same name or a numbered copy of it (`ObjectName.001`). Otherwise it is taken from the one source mesh with that name.

Only the numbers change: indentation, line endings and the rest of each line are kept. A rewritten `drawindexed` line is written as `count, offset, base`; a `draw` line keeps its own spacing.

## 5. Checks

All checks run before anything is written. If one fails, the target is not changed and the exit code is `2`.

- Every tuple in the result must come from the source, or be a target-only tuple that was kept on purpose.
- Every skinning `draw` and every vertex limit (base, LoD and CommandList) must equal the source's values.
- For every synced section, the index buffer file on disk is checked: the source meshes must end exactly at the end of the file, and no target draw may read past it.

After writing, the file is read back and checked again.
