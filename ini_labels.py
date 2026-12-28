"""Name XXMI draw calls after the comments of a mod's INI.

XXMI Tools writes a "; ObjectName (1280)" comment above every draw. Mod authors
then wrap draws in toggles and add their own comments above the if blocks:

    ; VariantName
    if $variant == 0
        ; ObjectName (1280)
        drawindexed = 3840, 0, 0
        ; PartName
        if $toggle == 0
            drawindexed = 960, 3840, 0
        endif
    endif

DrawLabeler reads such a section line by line and gives every draw its object
name. The rules:

1. A comment directly above a draw names that draw (other comments may be
   in between, code lines may not).
2. A draw without one takes the part name of the if block around it: the
   comment above a nested if ("; PartName"). After that block ends, the part
   name still names the unlabelled blocks and draws that follow, until a draw
   has its own comment again.
3. Otherwise the comment above the top-level if names the draw, then the last
   comment of the branch, then the section (the caller's fallback name).
4. A heading without a vertex count ("; VariantName") above a top-level if
   also names the unlabelled top-level blocks and draws after it, until the
   next comment is used:

       ; Main Top
       if $a == 0
           drawindexed = ...      Main Top
       endif
       if $b == 0
           drawindexed = ...      Main Top (no comment of its own)
       endif

   "; ObjectName (1280)" names one mesh, so it ends at its endif.

enclosing_labels() gives the labels of the if blocks around a draw, for a
caller that groups the draws by them ("; VariantName" above). Which of them
only group draws and which name one is for the caller to decide.

Commented-out code ("; drawindexed = ...", "; if $x == 1") is ignored, and a
comment directly above a commented-out draw belongs to that draw. A note
directly below "; ObjectName (count)" does not replace it.

This module does not use bpy, so it can be tested with plain Python.

A Blender importer that names its objects with these rules uses this file
too, so that INI-Sync reads the names of a customized INI exactly as the
objects were named.
"""
import re
from dataclasses import dataclass, field

# "ObjectName (1280)": a mesh label with its vertex count, as XXMI Tools writes it.
# Also matches an unclosed count at the end ("ObjectName (1280").
MESH_LABEL_COUNT_RE = re.compile(r"\(\s*\d+\s*(?:\)|$)")

# Commented-out INI code ("; if $x == 1", "; endif", "; drawindexed = ...",
# "; ; Label") is not an author label and must not rename the following draw.
COMMENTED_CODE_RE = re.compile(
    r"^(?:;|(?:else\s+)?if\s.*[$=<>!]|elif\s.*[$=<>!]|else$|endif$|\["
    r"|[$\w\\.]+(?:\s+[$\w\\.]+)*\s*=)",
    re.IGNORECASE,
)
COMMENTED_DRAW_RE = re.compile(r"^(?:drawindexed|draw)\s*=", re.IGNORECASE)

IF_RE = re.compile(r"^if\b", re.IGNORECASE)
# 3DMigoto accepts both "else if" and "elif".
ELSE_IF_RE = re.compile(r"^(?:else\s+if|elif)\b", re.IGNORECASE)


# Frames around a label: "===== ObjectName (1280) =====", "--- ObjectName ---".
DECORATION_RE = re.compile(r"^[\s=\-#]+|[\s=\-#]+$")


def split_mesh_label(comment: str) -> tuple[str, bool]:
    """Split "ObjectName (variant) (1280)" into ("ObjectName (variant)", True).

    Only the last "(count)" is the vertex count; earlier parentheses are part
    of the name. Text after the count and frames such as "===" are dropped.
    """
    matches = list(MESH_LABEL_COUNT_RE.finditer(comment))
    name = comment[:matches[-1].start()] if matches else comment
    name = DECORATION_RE.sub("", name) or comment.strip()
    return name, bool(matches)


@dataclass
class Comment:
    text: str = ""
    is_mesh_label: bool = False


@dataclass
class Block:
    """One open if block and the label of its current branch."""
    label: Comment | None
    # The part name in effect before this block, restored once it has ended.
    part_before: str
    # Tells one labelled branch from another with the same text.
    label_id: int = 0


@dataclass
class DrawLabeler:
    # The last comment, kept to name following draws of the branch (rule 3).
    _comment: Comment = field(default_factory=Comment)
    # Not yet used by a draw or an if: it is directly above what comes next.
    _comment_is_fresh: bool = False
    _previous_line_was_comment: bool = False

    _blocks: list[Block] = field(default_factory=list)

    # Rule 2: the part name, the depth of the block that set it, and whether
    # that block has ended (then _part_restore is the name to go back to).
    _part: str = ""
    _part_depth: int = 0
    _part_ended: bool = False
    _part_restore: str = ""

    # Rule 3: the label above the top-level if chain, and the same label while
    # it still names draws of the current branch (a labelled nested if takes
    # over until the next top-level branch).
    _root_label: str = ""
    _root_object: str = ""
    # Rule 4: the heading that names unlabelled top-level blocks and draws.
    _heading: str = ""
    # Never reset, so label ids are unique within one INI.
    _last_label_id: int = 0

    # --- line events -------------------------------------------------------

    def start_section(self) -> None:
        """A new [Section]: nothing carries over from the previous one."""
        self._comment = Comment()
        self._comment_is_fresh = False
        self._previous_line_was_comment = False
        self._blocks.clear()
        self._set_part("")
        self._root_label = self._root_object = self._heading = ""

    def comment(self, text: str) -> None:
        """A comment line, without its leading ";"."""
        name, is_mesh_label = split_mesh_label(text)
        if COMMENTED_CODE_RE.match(text):
            if self._previous_line_was_comment and COMMENTED_DRAW_RE.match(text):
                # "; ObjectName (count)" directly above a disabled draw labels
                # that disabled draw, not whatever comes next.
                self._comment = Comment()
                self._comment_is_fresh = False
            return
        if (
            self._previous_line_was_comment
            and self._comment.is_mesh_label
            and not is_mesh_label
        ):
            # A note directly below "; ObjectName (count)" does not replace it.
            return
        self._previous_line_was_comment = True
        self._comment = Comment(name, is_mesh_label)
        self._comment_is_fresh = bool(name)

    def code_line(self) -> None:
        """Any line that is not a comment (call it before the other events)."""
        self._previous_line_was_comment = False

    def statement(self) -> None:
        """A code line other than a draw or an if: the comment above it is no
        longer directly above a draw. It is kept for rule 3."""
        self._comment_is_fresh = False

    def conditional(self, line: str) -> bool:
        """Handle if / elif / else if / else / endif; False for other lines."""
        if IF_RE.match(line):
            self._open_block(self._take_fresh_comment())
        elif ELSE_IF_RE.match(line):
            self._next_branch(self._take_fresh_comment())
        elif line.lower() == "else":
            self._next_branch(self._take_fresh_comment())
        elif line.lower() == "endif":
            self._close_block()
        else:
            return False
        return True

    def draw(self) -> str:
        """The object name of a live drawindexed line, or "" for none."""
        own = self._take_fresh_comment()
        if own and not self._blocks:
            # A top-level draw with its own comment ends the heading (rule 4).
            self._heading = ""
        if own and self._part_ended:
            # A new comment after an ended part name: that name is over.
            self._set_part(self._part_restore)

        nested_label = next(
            (
                block.label.text
                for level, block in reversed(list(enumerate(self._blocks)))
                if level > 0 and block.label
            ),
            "",
        )
        return (
            (own.text if own else "")
            or self._part
            or self._root_object
            or nested_label
            or self._comment.text
            or self._heading
        )

    def enclosing_labels(self) -> list[tuple[int, str]]:
        """(label id, label) of the labelled if blocks around this line,
        outermost first. "; ObjectName (count)" mesh labels are left out: they
        name one mesh, they do not group draws."""
        return [
            (block.label_id, block.label.text)
            for block in self._blocks
            if block.label and block.label.text and not block.label.is_mesh_label
        ]

    def innermost_label(self) -> str:
        """The label of the innermost labelled if block around this line."""
        return next(
            (block.label.text for block in reversed(self._blocks) if block.label),
            "",
        )

    # --- internals -----------------------------------------------------------

    def _take_fresh_comment(self) -> Comment | None:
        """The comment directly above the current line, used up by it."""
        if not self._comment_is_fresh:
            return None
        self._comment_is_fresh = False
        return self._comment

    def _new_label_id(self) -> int:
        self._last_label_id += 1
        return self._last_label_id

    def _set_part(self, name: str, depth: int = 0) -> None:
        self._part = name
        self._part_depth = depth if name else 0
        self._part_ended = False
        self._part_restore = ""

    def _effective_part(self) -> str:
        """The part name to come back to after a block opened now."""
        return self._part_restore if self._part_ended else self._part

    def _open_block(self, label: Comment | None) -> None:
        # The last comment named the branch, not the draws inside it.
        self._comment = Comment()
        self._blocks.append(Block(label, self._effective_part(), self._new_label_id()))
        if len(self._blocks) == 1:
            if label:
                self._heading = "" if label.is_mesh_label else label.text
            self._root_label = self._root_object = label.text if label else self._heading
            self._set_part("")
        elif label:
            # A labelled nested branch names the mesh parts inside it instead
            # of the top-level label.
            self._root_object = ""
            self._set_part(label.text, len(self._blocks))

    def _next_branch(self, label: Comment | None) -> None:
        """else if / elif / else: a comment directly above labels the branch."""
        if not self._blocks:
            # A stray "else if" without an if before it (a broken INI): treat
            # it as an if, so the label above it still applies.
            self._open_block(label)
            return
        self._comment = Comment()
        if len(self._blocks) == 1:
            # A new top-level branch: part names of the previous one end, and
            # the label above the if chain names its draws again (rule 3).
            self._set_part("")
            self._root_object = self._root_label
        if label:
            self._blocks[-1].label = label
            self._blocks[-1].label_id = self._new_label_id()
            if len(self._blocks) == 1:
                self._root_label = self._root_object = label.text
            else:
                self._set_part(label.text, len(self._blocks))

    def _close_block(self) -> None:
        if not self._blocks:
            return
        block = self._blocks.pop()
        if self._part and not self._part_ended and self._part_depth > len(self._blocks):
            # The block that set the part name has ended; it still names what
            # follows until a draw has its own comment (rule 2).
            self._part_ended = True
            self._part_restore = block.part_before
        if not self._blocks:
            self._root_label = self._root_object = ""
            self._set_part("")
