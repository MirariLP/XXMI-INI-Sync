import tempfile
import unittest
from pathlib import Path

import xxmi_ini_sync as sync


SOURCE = """; Hero
[TextureOverrideHeroBodyBlend]
Draw = 120, 0
[TextureOverrideHeroBodyTexcoord]
[TextureOverrideHeroBodyVertexLimitRaise]
override_vertex_count = 120
override_byte_stride = 40
[TextureOverrideHeroBodyA]
; Arm (10)
drawindexed = 30, 0, 0
; Shirt (20)
drawindexed = 60, 30, 0
[TextureOverrideHeroHairBlend]
Draw = 10, 0
[TextureOverrideHeroHairTexcoord]
[TextureOverrideHeroHairVertexLimitRaise]
override_vertex_count = 10
override_byte_stride = 40
[TextureOverrideHeroHairA]
; Hair (10)
drawindexed = 24, 0, 0
"""

TARGET = """; Hero custom
[TextureOverrideHeroBodyBlend]
draw = 100,0
[TextureOverrideHeroBodyTexcoord]
[TextureOverrideHeroBodyVertexLimitRaise]

[TextureOverrideHeroBodyA]
if $shirt == 0
 drawindexed = 27, 0, 0
 drawindexed = 54, 27, 0
else
 drawindexed = 27, 0, 0
endif
[TextureOverrideHeroHairBlend]
draw = 9,0
[TextureOverrideHeroHairTexcoord]
[TextureOverrideHeroHairVertexLimitRaise]
[TextureOverrideHeroHairA]
drawindexed = 21, 0, 0
[TextureOverrideHeroExtraA]
drawindexed = 99, 0, 0
"""


class SyncTests(unittest.TestCase):
    def test_repeated_conditions_limits_and_target_only(self) -> None:
        source_lines = SOURCE.splitlines()
        target_lines = TARGET.splitlines()
        mod = "Hero"
        src = sync.source_meshes(source_lines, mod)
        tgt = sync.target_draws(target_lines, mod)
        plans, target_only, _ = sync.make_plans(src, tgt, {})
        updated = sync.apply_plans(target_lines, plans)
        limits = sync.source_limits(source_lines, mod)
        updated = sync.replace_limits(updated, mod, limits)
        rendered = "\n".join(updated)
        self.assertEqual(rendered.count("drawindexed = 30, 0, 0"), 2)
        self.assertIn("drawindexed = 60, 30, 0", rendered)
        self.assertIn("override_vertex_count = 120", rendered)
        self.assertIn("override_byte_stride = 40", rendered)
        self.assertIn(sync.Tuple3(99, 0, 0), target_only)
        source_tuples = {mesh.tuple for meshes in src.values() for mesh in meshes}
        sync.verify(updated, mod, source_tuples, set(target_only), limits)

    def test_ambiguous_cardinality_refuses(self) -> None:
        target = TARGET.replace(" drawindexed = 54, 27, 0\n", "")
        src = sync.source_meshes(SOURCE.splitlines(), "Hero")
        tgt = sync.target_draws(target.splitlines(), "Hero")
        with self.assertRaises(sync.SyncError):
            sync.make_plans(src, tgt, {})

    def test_discovery_prefers_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "disabled Hero.ini").write_text(SOURCE, encoding="utf-8")
            (path / "Hero.ini").write_text(TARGET, encoding="utf-8")
            source, target = sync.discover(path, None, None)
            self.assertEqual(source.name, "disabled Hero.ini")
            self.assertEqual(target.name, "Hero.ini")

    def test_discovery_uses_single_target_containing_source_name(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "disabled Hero.ini").write_text(SOURCE, encoding="utf-8")
            (path / "My Hero Custom.ini").write_text(TARGET, encoding="utf-8")
            source, target = sync.discover(path, None, None)
            self.assertEqual(source.name, "disabled Hero.ini")
            self.assertEqual(target.name, "My Hero Custom.ini")

    def test_discovery_rejects_multiple_name_matches(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "disabled Hero.ini").write_text(SOURCE, encoding="utf-8")
            (path / "Hero Custom.ini").write_text(TARGET, encoding="utf-8")
            (path / "Hero Alternate.ini").write_text(TARGET, encoding="utf-8")
            with self.assertRaises(sync.SyncError):
                sync.discover(path, None, None)

    def test_separate_index_buffers_do_not_cross_map(self) -> None:
        source = """[TextureOverrideHeroHairA]
; Hair A
drawindexed = 30, 0, 0
[TextureOverrideHeroHairB]
; Phone
drawindexed = 12, 0, 0
; Hair B
drawindexed = 60, 12, 0
"""
        target = """[TextureOverrideHeroHairA]
drawindexed = 30, 0, 0
[TextureOverrideHeroHairB]
drawindexed = 60, 12, 0
drawindexed = 12, 0, 0
"""
        src = sync.source_meshes(source.splitlines(), "Hero")
        tgt = sync.target_draws(target.splitlines(), "Hero")
        plans, _, _ = sync.make_plans(src, tgt, {})
        self.assertEqual(sync.apply_plans(target.splitlines(), plans), target.splitlines())

    def test_end_to_end_apply_backup_preservation_and_idempotence(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            source = path / "disabled Hero.ini"
            target = path / "Hero.ini"
            source.write_text(SOURCE, encoding="utf-8")
            target.write_text(TARGET, encoding="utf-8")
            self.assertEqual(sync.main(["--directory", str(path), "--apply"]), 0)
            result = target.read_text(encoding="utf-8")
            self.assertIn("if $shirt == 0", result)
            self.assertIn("[TextureOverrideHeroExtraA]", result)
            self.assertIn("drawindexed = 99, 0, 0", result)
            self.assertIn("override_vertex_count = 120", result)
            self.assertEqual(len(list(path.glob("Hero.ini.*.bak"))), 1)
            self.assertEqual(sync.main(["--directory", str(path)]), 0)

    def test_inconsistent_conditional_variant_is_rejected(self) -> None:
        source = """[TextureOverrideHeroBodyA]
drawindexed = 200, 100, 0
drawindexed = 200, 300, 0
"""
        target = """[TextureOverrideHeroBodyA]
drawindexed = 200, 100, 0
drawindexed = 200, 300, 0
drawindexed = 200, 190, 0
"""
        with self.assertRaises(sync.SyncError):
            sync.make_plans(
                sync.source_meshes(source.splitlines(), "Hero"),
                sync.target_draws(target.splitlines(), "Hero"),
                {},
            )

    def test_reordered_author_export_maps_by_count_signature(self) -> None:
        source = """[TextureOverrideHeroBodyA]
; Body
drawindexed = 300, 0, 0
; Buckle
drawindexed = 20, 300, 0
; Sleeve A
drawindexed = 90, 320, 0
; Sleeve B
drawindexed = 90, 410, 0
; Resized cloth A
drawindexed = 180, 500, 0
; Resized cloth B
drawindexed = 180, 680, 0
"""
        target = """[TextureOverrideHeroBodyA]
drawindexed = 20, 0, 0
drawindexed = 300, 20, 0
drawindexed = 90, 320, 0
drawindexed = 90, 410, 0
drawindexed = 200, 500, 0
drawindexed = 200, 700, 0
"""
        src = sync.source_meshes(source.splitlines(), "Hero")
        tgt = sync.target_draws(target.splitlines(), "Hero")
        plans, _, _ = sync.make_plans(src, tgt, {})
        mapping = plans[0].mapping
        self.assertEqual(mapping[sync.Tuple3(20, 0, 0)], sync.Tuple3(20, 300, 0))
        self.assertEqual(mapping[sync.Tuple3(300, 20, 0)], sync.Tuple3(300, 0, 0))
        self.assertEqual(mapping[sync.Tuple3(200, 500, 0)], sync.Tuple3(180, 500, 0))
        self.assertEqual(mapping[sync.Tuple3(200, 700, 0)], sync.Tuple3(180, 680, 0))
        self.assertIn("count signatures", plans[0].confidence)


# Both meshes changed size. Nearest-count guessing pairs them crosswise (120 is nearer to
# 100 than to 300), so only the names can match them correctly.
RESIZED_SOURCE = """[TextureOverrideHeroBodyA]
; Coat (50)
drawindexed = 300, 0, 0
; Belt (20)
drawindexed = 100, 300, 0
"""

RESIZED_TARGET = """[TextureOverrideHeroBodyA]
; Coat (20)
if $coat == 1
 drawindexed = 120, 0, 0
endif
; Belt (45)
drawindexed = 280, 120, 0
"""

LEGS_SOURCE = """; Hero
[TextureOverrideHeroLegsA]
hash = 1234abcd
match_first_index = 0
ib = ResourceHeroLegsAIB
; Boot (10)
drawindexed = 30, 0, 0
; Leg (40)
drawindexed = 120, 30, 0
[ResourceHeroLegsAIB]
type = Buffer
format = DXGI_FORMAT_R32_UINT
filename = HeroLegsA.ib
"""

LEGS_TARGET = """; Hero custom
[TextureOverrideHeroLegs]
hash = 1234abcd
match_first_index = 0
ib = ResourceHeroLegsIB
; Boot (9)
if $boot == 0
 drawindexed = 30, 0, 0
endif
; Leg (35)
drawindexed = 100, 30, 0
[ResourceHeroLegsIB]
type = Buffer
format = DXGI_FORMAT_R32_UINT
filename = HeroLegs.ib
"""


class RenamedAndResizedTests(unittest.TestCase):
    def plans(self, source: str, target: str) -> list[sync.GroupPlan]:
        src = sync.source_meshes(source.splitlines(), "Hero")
        tgt = sync.target_draws(target.splitlines(), "Hero")
        names = sync.target_names(target.splitlines(), "Hero")
        return sync.make_plans(src, tgt, {}, names)[0]

    def test_mesh_names_match_resized_meshes(self) -> None:
        mapping = self.plans(RESIZED_SOURCE, RESIZED_TARGET)[0].mapping
        self.assertEqual(mapping[sync.Tuple3(120, 0, 0)], sync.Tuple3(300, 0, 0))
        self.assertEqual(mapping[sync.Tuple3(280, 120, 0)], sync.Tuple3(100, 300, 0))

    def test_count_guess_that_reorders_meshes_is_refused(self) -> None:
        unnamed = "\n".join(line for line in RESIZED_TARGET.splitlines() if not line.startswith(";"))
        with self.assertRaises(sync.SyncError):
            self.plans(RESIZED_SOURCE, unnamed)

    def write_legs(self, path: Path, new_ib_indices: int = 150) -> Path:
        (path / "disabled Hero.ini").write_text(LEGS_SOURCE, encoding="utf-8")
        (path / "HeroLegsA.ib").write_bytes(b"\0" * 4 * new_ib_indices)
        (path / "HeroLegs.ib").write_bytes(b"\0" * 4 * 130)
        target = path / "Hero.ini"
        target.write_text(LEGS_TARGET, encoding="utf-8")
        return target

    def test_renamed_section_is_paired_and_its_resource_follows(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = self.write_legs(Path(folder))
            self.assertEqual(sync.main(["--directory", folder, "--apply", "--no-backup"]), 0)
            result = target.read_text(encoding="utf-8")
            self.assertIn("drawindexed = 120, 30, 0", result)
            self.assertIn("filename = HeroLegsA.ib", result)
            self.assertIn("; Leg (40)", result)
            self.assertIn("; Boot (10)", result)
            self.assertIn("if $boot == 0", result)

    def test_index_buffer_size_mismatch_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = self.write_legs(Path(folder), new_ib_indices=140)
            self.assertEqual(sync.main(["--directory", folder, "--apply", "--no-backup"]), 2)
            self.assertEqual(target.read_text(encoding="utf-8"), LEGS_TARGET)

    def test_missing_index_buffer_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = self.write_legs(Path(folder))
            (Path(folder) / "HeroLegsA.ib").unlink()
            self.assertEqual(sync.main(["--directory", folder, "--apply", "--no-backup"]), 2)
            self.assertEqual(target.read_text(encoding="utf-8"), LEGS_TARGET)

    def test_unsynced_source_section_fails_unless_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            target = self.write_legs(path)
            target.write_text(LEGS_TARGET.replace("hash = 1234abcd", "hash = ffffffff"), encoding="utf-8")
            self.assertEqual(sync.main(["--directory", folder, "--apply", "--no-backup"]), 2)
            self.assertEqual(sync.main(["--directory", folder, "--allow-unsynced"]), 0)

    def write_command_list_mod(self, path: Path, target_text: str = "") -> Path:
        (path / "disabled Hero.ini").write_text(COMMAND_LIST_SOURCE, encoding="utf-8")
        (path / "HeroBodyA2.ib").write_bytes(b"\0" * 4 * 90)
        (path / "HeroBodyA.ib").write_bytes(b"\0" * 4 * 81)
        target = path / "Hero.ini"
        target.write_text(target_text or COMMAND_LIST_TARGET, encoding="utf-8")
        return target

    def test_draws_in_a_command_list_are_synced(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = self.write_command_list_mod(Path(folder))
            self.assertEqual(sync.main(["--directory", folder, "--apply", "--no-backup"]), 0)
            result = target.read_text(encoding="utf-8")
            self.assertIn("\ndrawindexed = 30, 0, 0", result)
            self.assertIn("\tdrawindexed = 60, 30, 0", result)
            self.assertIn("; Shirt (20)", result)
            self.assertIn("filename = HeroBodyA2.ib", result)
            # Every runner still runs the same list; nothing else is touched.
            self.assertEqual(result.count("run = CommandListHeroBodyA"), 2)
            self.assertEqual(result.count("run = CommandList\\ZZMI\\SetTextures"), 2)
            self.assertIn("if $shirt == 0", result)

    def test_command_list_run_by_two_source_sections_is_refused(self) -> None:
        shared = COMMAND_LIST_TARGET.replace(
            "[TextureOverrideHeroLoDBodyA]",
            "[TextureOverrideHeroHairA]\nhash = 1234abcd\nmatch_first_index = 0\nrun = CommandListHeroBodyA\n\n"
            "[TextureOverrideHeroLoDBodyA]",
        )
        with tempfile.TemporaryDirectory() as folder:
            target = self.write_command_list_mod(Path(folder), shared)
            self.assertEqual(sync.main(["--directory", folder, "--apply", "--no-backup"]), 2)
            self.assertEqual(target.read_text(encoding="utf-8"), shared)


    def test_limits_in_command_lists_and_lod_sections_follow(self) -> None:
        target = TARGET.replace(
            "[TextureOverrideHeroBodyBlend]\ndraw = 100,0\n",
            "[TextureOverrideHeroBodyBlend]\nrun = CommandListHeroBodyBlend\n"
            "[TextureOverrideHeroLoDBodyBlend]\nrun = CommandListHeroBodyBlend\n"
            "[CommandListHeroBodyBlend]\nif DRAW_TYPE == 1\n\tdraw = 100, 0\nendif\n",
        ).replace(
            "[TextureOverrideHeroBodyVertexLimitRaise]\n",
            "[TextureOverrideHeroBodyVertexLimitRaise]\noverride_vertex_count = 100\noverride_byte_stride = 40\n"
            "[TextureOverrideHeroLoDBodyVertexLimitRaise]\noverride_vertex_count = 100\noverride_byte_stride = 40\n"
            "[TextureOverrideHeroLoD2BodyVertexLimitRaise]\noverride_vertex_count = 100\noverride_byte_stride = 40\n",
        )
        limits = sync.source_limits(SOURCE.splitlines(), "Hero")
        with self.assertRaises(sync.SyncError):  # the stale values are caught ...
            sync.verify(target.splitlines(), "Hero", set(), {sync.Tuple3(27, 0, 0), sync.Tuple3(54, 27, 0), sync.Tuple3(21, 0, 0), sync.Tuple3(99, 0, 0)}, limits)
        updated = sync.replace_limits(target.splitlines(), "Hero", limits)
        rendered = "\n".join(updated)
        self.assertIn("\tdraw = 120, 0", rendered)  # ... and replaced, spacing kept
        self.assertNotIn("100", rendered)
        self.assertEqual(rendered.count("override_vertex_count = 120"), 3)
        self.assertEqual(rendered.count("run = CommandListHeroBodyBlend"), 2)
        sync.verify(updated, "Hero", set(), {sync.Tuple3(27, 0, 0), sync.Tuple3(54, 27, 0), sync.Tuple3(21, 0, 0), sync.Tuple3(99, 0, 0)}, limits)


    def test_duplicate_names_take_their_own_mesh_count(self) -> None:
        source = (
            "[TextureOverrideHeroBodyA]\n; ObjectName (10)\ndrawindexed = 30, 0, 0\n"
            "; ObjectName.001 (20)\ndrawindexed = 60, 30, 0\n"
        )
        target = (
            "[TextureOverrideHeroBodyA]\nif $variant == 0\n\t; ObjectName (9)\n\tdrawindexed = 27, 0, 0\n"
            "else if $variant == 1\n\t; ObjectName (9)\n\tdrawindexed = 54, 27, 0\nendif\n"
        )
        src = sync.source_meshes(source.splitlines(), "Hero")
        tgt = sync.target_draws(target.splitlines(), "Hero")
        names = sync.target_names(target.splitlines(), "Hero")
        plans, _, _ = sync.make_plans(src, tgt, {}, names)
        self.assertEqual(plans[0].confidence, "mesh names")
        updated = sync.apply_plans(target.splitlines(), plans)
        updated = sync.update_comment_counts(updated, src, {"TextureOverrideHeroBodyA": "TextureOverrideHeroBodyA"})
        self.assertEqual(
            [line.strip() for line in updated if line.strip().startswith(("; ", "drawindexed"))],
            ["; ObjectName (10)", "drawindexed = 30, 0, 0", "; ObjectName (20)", "drawindexed = 60, 30, 0"],
        )

    def test_label_above_an_if_chain_names_the_draws_of_every_branch(self) -> None:
        # "; ObjectA (10)" names the unlabelled draw in both branches; the nested
        # "; ObjectB (20)" must not carry over into the else-if branch.
        source = (
            "[TextureOverrideHeroBodyA]\n; ObjectA (10)\ndrawindexed = 30, 0, 0\n; ObjectB (20)\ndrawindexed = 60, 30, 0\n"
            "; ObjectA.001 (10)\ndrawindexed = 30, 90, 0\n; ObjectB.001 (20)\ndrawindexed = 60, 120, 0\n"
        )
        target = (
            "[TextureOverrideHeroBodyA]\n; ObjectA (9)\nif $variant == 0\n\tif $toggle == 0\n\t\tdrawindexed = 27, 0, 0\n\tendif\n"
            "\t; ObjectB (18)\n\tif $part == 0\n\t\tdrawindexed = 54, 27, 0\n\tendif\n"
            "elif $variant == 1\n\tif $toggle == 0\n\t\tdrawindexed = 27, 81, 0\n\tendif\n"
            "\t; ObjectB (18)\n\tif $part == 0\n\t\tdrawindexed = 54, 108, 0\n\tendif\nendif\n"
        )
        names = sync.target_names(target.splitlines(), "Hero")
        self.assertEqual(sorted(names["TextureOverrideHeroBodyA"].values()), ["objecta", "objecta", "objectb", "objectb"])
        src = sync.source_meshes(source.splitlines(), "Hero")
        tgt = sync.target_draws(target.splitlines(), "Hero")
        plans, _, _ = sync.make_plans(src, tgt, {}, names)
        self.assertEqual(plans[0].confidence, "mesh names")
        self.assertEqual(
            {old.compact(): new.compact() for old, new in plans[0].mapping.items()},
            {"27,0,0": "30,0,0", "54,27,0": "60,30,0", "27,81,0": "30,90,0", "54,108,0": "60,120,0"},
        )

    def test_heading_names_the_following_unlabelled_blocks(self) -> None:
        # "; VariantName" (no count) heads several unlabelled blocks; "; ObjectA (10)"
        # names one mesh and ends at its endif. A stray "else if" keeps its label.
        target = (
            "[TextureOverrideHeroBodyA]\n; VariantName\nif $a == 0\n\tdrawindexed = 30, 0, 0\nendif\n"
            "if $b == 0\n\tdrawindexed = 60, 30, 0\nendif\n"
            "; ObjectA (10)\nif $c == 0\n\tdrawindexed = 12, 90, 0\nendif\n"
            "if $d == 0\n\tdrawindexed = 6, 102, 0\nendif\n"
            "[TextureOverrideHeroHairA]\n; ObjectB\nelse if $e == 1\n\tdrawindexed = 9, 0, 0\nendif\n"
        )
        names = sync.target_names(target.splitlines(), "Hero", {"variantname", "objectb"})
        self.assertEqual(sorted(names["TextureOverrideHeroBodyA"].values()), ["objecta", "variantname", "variantname"])
        self.assertEqual(list(names["TextureOverrideHeroHairA"].values()), ["objectb"])

    def test_enclosing_labels_leave_out_mesh_labels(self) -> None:
        from ini_labels import DrawLabeler

        labeler = DrawLabeler()
        found = []
        lines = (
            "; VariantName\nif $variant == 0\n; ObjectA (10)\nif $a == 0\n"
            "drawindexed = 30, 0, 0\nendif\n; ObjectB\nif $b == 0\ndrawindexed = 6, 30, 0\n"
            "endif\n; VariantName2\nelse if $variant == 1\ndrawindexed = 9, 36, 0\nendif\n"
        ).splitlines()
        for line in lines:
            if line.startswith(";"):
                labeler.comment(line[1:].strip())
                continue
            labeler.code_line()
            if not labeler.conditional(line):
                name = labeler.draw()
                found.append((name, [label for _, label in labeler.enclosing_labels()]))
        self.assertEqual(found, [
            ("ObjectA", ["VariantName"]),
            ("ObjectB", ["VariantName", "ObjectB"]),
            ("VariantName2", ["VariantName2"]),
        ])

    def test_draw_with_another_parts_index_buffer_belongs_to_that_part(self) -> None:
        target = (
            "[TextureOverrideHeroBodyA]\nib = ResourceHeroBodyAIB\n; ObjectA (10)\ndrawindexed = 30, 0, 0\n"
            "[TextureOverrideHeroTopA]\nib = ResourceHeroTopAIB\n; ObjectB (5)\ndrawindexed = 12, 0, 0\n"
            "ib = ResourceHeroBodyAIB\ndrawindexed = 30, 0, 0\n"
        )
        tgt = sync.target_draws(target.splitlines(), "Hero")
        self.assertEqual([value.compact() for _, value in tgt["TextureOverrideHeroBodyA"]], ["30,0,0", "30,0,0"])
        self.assertEqual([value.compact() for _, value in tgt["TextureOverrideHeroTopA"]], ["12,0,0"])


COMMAND_LIST_SOURCE = """; Hero
[TextureOverrideHeroBodyA]
hash = 1234abcd
match_first_index = 0
ib = ResourceHeroBodyAIB
; Arm (10)
drawindexed = 30, 0, 0
; Shirt (20)
drawindexed = 60, 30, 0
[TextureOverrideHeroHairA]
hash = 5678abcd
match_first_index = 0
; Hair (5)
drawindexed = 12, 0, 0
[ResourceHeroBodyAIB]
type = Buffer
format = DXGI_FORMAT_R32_UINT
filename = HeroBodyA2.ib
"""

COMMAND_LIST_TARGET = """; Hero custom
[TextureOverrideHeroBodyA]
hash = 1234abcd
match_first_index = 0
run = CommandListHeroBodyA
run = CommandList\\ZZMI\\SetTextures

[TextureOverrideHeroLoDBodyA]
hash = 9999abcd
match_first_index = 0
run = CommandListHeroBodyA
run = CommandList\\ZZMI\\SetTextures

[TextureOverrideHeroHairA]
hash = 5678abcd
match_first_index = 0
; Hair (5)
drawindexed = 12, 0, 0

[CommandListHeroBodyA]
ib = ResourceHeroBodyAIB
; Arm (10)
drawindexed = 27, 0, 0
; Shirt (18)
if $shirt == 0
\tdrawindexed = 54, 27, 0
endif

[ResourceHeroBodyAIB]
type = Buffer
format = DXGI_FORMAT_R32_UINT
filename = HeroBodyA.ib
"""


if __name__ == "__main__":
    unittest.main()
