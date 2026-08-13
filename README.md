# XXMI INI Sync

!Created mostly by Codex with small additions by MirariLP!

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
- Customized targets commonly omit per-mesh comments. Unchanged index-count families are matched first, including repeated counts in their local occurrence order. Changed-count families are accepted only when their frequency and nearest count produce a unique one-to-one match. This supports reordered exports without pairing unrelated meshes by global offset.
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
