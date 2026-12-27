# XXMI INI Sync

!Created mostly by AI with small additions by MirariLP!

When you re-export a mod with XXMI Tools, the new INI has new mesh numbers, but your customized INI (toggles, conditions, textures, command lists) still has the old ones. `xxmi_ini_sync.py` copies the new numbers into your customized INI and leaves everything else as it is.

Python 3.10 or newer is required. The tool has no other dependencies.

> **Tested only with Zenless Zone Zero (ZZMI).** Other XXMI games (GIMI, SRMI, WWMI, ...) may work, but probably won't, because their exported INIs are structured differently. Always do a dry run first and check the result in game.

How the tool matches meshes and what it checks is described in [HOW_IT_WORKS.md](HOW_IT_WORKS.md).

## Usage

1. Re-export the mod. The freshly generated INI should be named `disabled <Name>.ini` (for example `disabled Character.ini`; rename it if needed), so XXMI does not load it, and sit next to your customized INI.
2. Do a dry run. It shows what would change and writes nothing:

   ```powershell
   $modDirectory = Read-Host "Path to the mod directory"
   python .\xxmi_ini_sync.py --directory $modDirectory --diff
   ```

3. If the changes look right, apply them:

   ```powershell
   python .\xxmi_ini_sync.py --directory $modDirectory --apply
   ```

Run these from the cloned `XXMI-INI-Sync` folder. `$modDirectory` can also be set directly, for example `$modDirectory = "C:\XXMI Launcher\ZZMI\Mods\Character"`.

If PowerShell is already open in the mod folder, give the path to the program instead and use `--directory .`:

```powershell
$programPath = Read-Host "Path to xxmi_ini_sync.py"
python $programPath --directory . --diff
python $programPath --directory . --apply
```

Applying first saves a copy of your INI as `<name>.ini.<date>-<time>.bak` next to it. To undo the sync, delete the INI and rename the `.bak` back.

### Which files are used

- **Source** (the new numbers): the single `disabled *.ini` in the mod folder.
- **Target** (your customized INI): for `disabled Character.ini`, the file `Character.ini`. If that does not exist, the one other INI whose name contains `Character`.

If the folder has several candidates, name the files yourself:

```powershell
python .\xxmi_ini_sync.py `
  --directory $modDirectory `
  --source "disabled Character.ini" `
  --target "CharacterCustom.ini" `
  --apply
```

## What gets updated

- `drawindexed` counts and offsets of every mesh, also when they are inside `if` blocks or in a CommandList.
- The vertex count of each component: `override_vertex_count` and `override_byte_stride`, and the skinning pass `draw = N, 0`, including their LoD sections.
- The `filename` of index buffers whose file was renamed by the export (for example `CharacterLegs.ib` to `CharacterLegsA.ib`).
- The vertex counts in `; ObjectName (1280)` comments.

Draws that only exist in your INI are kept as they are.

## Options

| Option | Meaning |
|---|---|
| `--directory <folder>` | Mod folder containing the source and target INI (default: the current folder) |
| `--source <file>` | The freshly generated INI the numbers come from (default: the single `disabled *.ini`) |
| `--target <file>` | The customized INI that is updated (default: see [Which files are used](#which-files-are-used)) |
| `--diff` | Print the changes as a unified diff |
| `--apply` | Write the changes; without it nothing is written |
| `--no-backup` | Do not create the `.bak` copy when applying |
| `--mapping <file.json>` | Use your own mesh mapping, see [Mapping file](#mapping-file) |
| `--write-mapping-template <file.json>` | After a successful run, save the mapping that was used as JSON |
| `--allow-unsynced` | Continue when a section of the new export has no matching section in your INI; that section is left unsynced |

`python .\xxmi_ini_sync.py -h` shows the same list.

## When it stops

The tool never guesses. If it cannot match something safely, it prints `ERROR: ...` and does not change your INI.

| Message | What to do |
|---|---|
| `Source group ... has no matching section in the target` | The new export has a section your INI lacks. Add it to your INI, or pass `--allow-unsynced` if leaving it out is intended. |
| `Ambiguous group ...` | Some meshes could not be told apart. Keep the generated `; ObjectName (count)` comments above the draws in your INI (see the tip below), or use a [mapping file](#mapping-file). |
| `Index buffer check failed` | The `.ib` file does not match the INI's numbers, for example because the export did not finish or the wrong file is loaded. Re-export. |
| `Source discovery found ...` / `Target discovery ...` | Several INIs qualify. Use `--source` and `--target`. |

**Tip: keep the mesh comments.** Meshes are matched by the `; ObjectName (count)` comments XXMI Tools writes above each draw. If your INI has the same object in several variants (for example under `if $variant == 0` and `else if $variant == 1`), name the objects in Blender `ObjectName`, `ObjectName.001`, `ObjectName.002` in the order they appear in the INI, from top to bottom. The tool then matches them on its own.

## Mapping file

For a mod that deliberately merges, removes or splits meshes, tell the tool which old draw becomes which new one. A mapping uses the old `drawindexed` values of your INI as keys and the new ones from the export as values:

```json
{
  "groups": {
    "TextureOverrideCharacterBodyA": {
      "22188,1206,0": "22188,0,0"
    }
  }
}
```

Every old draw of a listed section needs an entry. Use it with:

```powershell
$mappingFile = Read-Host "Path to the mapping JSON file"
python .\xxmi_ini_sync.py `
  --directory $modDirectory `
  --mapping $mappingFile `
  --apply
```

`--write-mapping-template mapping.json` saves the mapping of a successful run. Keeping it with a heavily customized mod makes later updates easy to review. It is only written when the run succeeds, so when a run stops, write the mapping by hand in the format above.

## Exit codes

`0` means success. `2` means the run stopped and your INI was not changed.
