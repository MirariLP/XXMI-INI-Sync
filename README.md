# XXMI INI Sync

!Created mostly by AI with small additions by MirariLP!

`xxmi_ini_sync.py` transfers generated mesh numbers into a customized XXMI INI while preserving its toggles, conditions, resources, textures, command lists, and target-only geometry.

Python 3.10 or newer is required. The tool has no third-party dependencies.

## Normal use

The command needs two locations:

- The first path is the location of this program: `xxmi_ini_sync.py`.
- `--directory` is the mod folder containing the source and target INI files.

Open PowerShell in the cloned `XXMI-INI-Sync` repository, then enter the mod directory when prompted:

```powershell
$modDirectory = Read-Host "Path to the mod directory"
python .\xxmi_ini_sync.py --directory $modDirectory --diff
```

Apply after reviewing the report:

```powershell
python .\xxmi_ini_sync.py --directory $modDirectory --apply
```

You can also pass a path variable that you defined yourself:

```powershell
python .\xxmi_ini_sync.py --directory $modDirectory --diff
python .\xxmi_ini_sync.py --directory $modDirectory --apply
```

If PowerShell is open inside the mod folder, enter the program path when prompted and use `--directory .`:

```powershell
$programPath = Read-Host "Path to xxmi_ini_sync.py"
python $programPath --directory . --diff
python $programPath --directory . --apply
```

By default, it selects the single `disabled *.ini` as source. If the source is `disabled Character.ini`, it prefers an exact target named `Character.ini`; otherwise it uses the single non-disabled `.ini` whose filename contains `Character`. If multiple files match, specify the target explicitly.

```powershell
python .\xxmi_ini_sync.py `
  --directory $modDirectory `
  --source "disabled Character.ini" `
  --target "CharacterCustom.ini" `
  --apply
```

Applying creates a timestamped `.bak` beside the target. Use `--no-backup` only when another backup already exists.
The destination itself is never renamed; changes are written back to the exact target filename.

## Safety model

- Source meshes are identified from generated sections and their mesh comments. Each draw section/index buffer is mapped independently, because offsets can restart at zero in sections such as Hair A and Hair B.
- Repeated target tuples are updated consistently across conditional branches.
- Meshes are matched by name first: the generated `; Name (count)` comment above a draw (or above the `if` block around it) names that draw in the target as well. A name is used only when it labels exactly one source mesh and one target draw.
- Draws without a usable name fall back to index counts. Unchanged index-count families are matched first, including repeated counts in their local occurrence order. Changed-count families are accepted only when their frequency and nearest count produce a unique one-to-one match that keeps those meshes in their original order; a guess that reorders them is refused. This supports reordered exports without pairing unrelated meshes by global offset.
- A target section whose name is not in the source (for example `TextureOverrideCharacterLegs` against a re-exported `TextureOverrideCharacterLegsA`) is paired with the source section that has the same `hash` and `match_first_index`.
- When the source binds a paired section's `ib`/`vbN` slot to a different file (for example `CharacterLegsA.ib` instead of `CharacterLegs.ib`), the target resource's `filename` is updated to match.
- Before writing, every synced section is checked against its index buffer on disk: the source meshes must end exactly at the end of the file, and no target draw may read past it.
- The vertex counts in `; Name (count)` comments are refreshed from the source.
- A source section with no counterpart in the target stops the run with exit code `2`, because a half-synced INI breaks the mod. Pass `--allow-unsynced` if leaving it out is intended.
- Target-only groups are preserved and reported.
- Numerically inconsistent conditional variants are not guessed. Start from a clean customized author INI or provide an explicit reviewed mapping.
- Draw, `override_vertex_count`, and `override_byte_stride` are transferred for groups present in both files.
- The program verifies all source-backed tuples and limits before and after writing.
- If source and target mesh cardinality cannot be reconciled safely, it exits without modifying the file.

## Ambiguous customizations

For a mod that deliberately merges, removes, or splits source meshes, provide a JSON mapping. A mapping uses old target tuples as keys and new source tuples as values:

```json
{
  "groups": {
    "TextureOverrideCharacterBodyA": {
      "22188,1206,0": "22188,0,0"
    }
  }
}
```

Use it with:

```powershell
$mappingFile = Read-Host "Path to the mapping JSON file"
python .\xxmi_ini_sync.py `
  --directory $modDirectory `
  --mapping $mappingFile `
  --apply
```

`--write-mapping-template mapping.json` writes the mapping inferred during a successful dry run. Keeping this file with a heavily customized mod makes later updates explicit and reviewable.

Exit code `0` means success. Exit code `2` means discovery, parsing, ambiguity, or verification failed and the target was not written.
