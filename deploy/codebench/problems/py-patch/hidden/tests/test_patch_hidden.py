import pytest

from patchlib import PatchError, apply

NL = "\\ No newline at end of file"


def text(*lines):
    return "".join(f"{x}\n" for x in lines)


OLD = text(*(f"line {i}" for i in range(1, 21)))
SEVEN = """@@ -2,7 +2,7 @@
 line 2
 line 3
 line 4
-line 5
+five
 line 6
 line 7
 line 8
"""


def test_fuzz_leaves_out_context_at_both_ends():
    moved = OLD.replace("line 2\n", "two\n")
    with pytest.raises(PatchError):
        apply(moved, SEVEN)
    assert apply(moved, SEVEN, fuzz=1) == moved.replace("line 5\n", "five\n")
    worse = moved.replace("line 3\n", "three\n")
    with pytest.raises(PatchError):
        apply(worse, SEVEN, fuzz=1)
    assert apply(worse, SEVEN, fuzz=2) == worse.replace("line 5\n", "five\n")
    # Only the ends: a changed line inside the context is never fuzzed away.
    inner = OLD.replace("line 4\n", "four\n")
    with pytest.raises(PatchError) as e:
        apply(inner, SEVEN, fuzz=2)
    assert e.value.hunk == 1
    # Fuzz and moving together.
    assert apply("x\ny\n" + moved, SEVEN, fuzz=1) == "x\ny\n" + moved.replace("line 5\n", "five\n")


def test_fuzz_counts_each_end_on_its_own():
    # No leading context at all: fuzz 1 leaves out one trailing line only.
    diff = "@@ -1,3 +1,3 @@\n-line 1\n+one\n line 2\n line 3\n"
    assert apply(OLD.replace("line 3\n", "3\n"), diff, fuzz=1) == OLD.replace("line 3\n", "3\n").replace("line 1\n", "one\n")


def test_nearest_and_the_earlier_on_a_tie():
    original = text("x", "y", "m", "m", "m", "m", "x", "y")
    diff = "@@ -4,2 +4,2 @@\n-x\n-y\n+X\n+Y\n"
    assert apply(original, diff) == text("X", "Y", "m", "m", "m", "m", "x", "y")
    diff = "@@ -6,2 +6,2 @@\n-x\n-y\n+X\n+Y\n"
    assert apply(original, diff) == text("x", "y", "m", "m", "m", "m", "X", "Y")


def test_the_offset_carries_to_the_next_hunk():
    original = text("new1", "new2", "a", "b", "c", *["z"] * 7)
    diff = "@@ -1,3 +1,3 @@\n a\n-b\n+B\n c\n@@ -6,2 +6,1 @@\n-z\n-z\n+Q\n"
    assert apply(original, diff) == text("new1", "new2", "a", "B", "c", "z", "z", "Q", "z", "z", "z")


def test_hunks_may_not_overlap_or_go_back():
    diff = "@@ -5,1 +5,1 @@\n-line 5\n+five\n@@ -4,2 +4,2 @@\n line 4\n-line 5\n+5\n"
    with pytest.raises(PatchError) as e:
        apply(OLD, diff)
    assert e.value.hunk == 2


def test_missing_newlines():
    diff = f"@@ -1,2 +1,2 @@\n a\n-b\n{NL}\n+b\n"
    assert apply("a\nb", diff) == "a\nb\n"
    assert apply("a\nb\n", diff, reverse=True) == "a\nb"
    with pytest.raises(PatchError):
        apply("a\nb\n", diff)
    with pytest.raises(PatchError):
        apply("a\nb", "@@ -1,2 +1,2 @@\n a\n-b\n+c\n")
    assert apply("a\nb\n", f"@@ -1,2 +1,2 @@\n a\n-b\n+c\n{NL}\n") == "a\nc"


def test_reverse():
    diff = "@@ -3,3 +3,4 @@\n line 3\n-line 4\n+four\n+4b\n line 5\n"
    new = apply(OLD, diff)
    assert new == OLD.replace("line 4\n", "four\n4b\n")
    assert apply(new, diff, reverse=True) == OLD
    with pytest.raises(PatchError):
        apply(OLD, diff, reverse=True)


def test_insertions_and_deletions():
    assert apply(OLD, "@@ -0,0 +1,2 @@\n+first\n+second\n") == "first\nsecond\n" + OLD
    assert apply(OLD, "@@ -20,0 +21,1 @@\n+last\n") == OLD + "last\n"
    assert apply(OLD, "@@ -7,0 +8 @@\n+after seven\n") == OLD.replace("line 7\n", "line 7\nafter seven\n")
    assert apply(OLD, "@@ -1,2 +0,0 @@\n-line 1\n-line 2\n") == OLD.replace("line 1\nline 2\n", "")
    assert apply("", "@@ -0,0 +1 @@\n+only\n") == "only\n"


def test_header_defaults_empty_lines_and_carriage_returns():
    assert apply(OLD, "@@ -3 +3 @@ def f():\n-line 3\n+three\n") == OLD.replace("line 3\n", "three\n")
    assert apply("a\n\nb\n", "@@ -1,3 +1,3 @@\n a\n\n-b\n+B\n") == "a\n\nB\n"
    assert apply("a\r\nb\r\n", "@@ -1,2 +1,2 @@\n a\r\n-b\r\n+c\r\n") == "a\r\nc\r\n"
    with pytest.raises(PatchError):
        apply("a\r\nb\r\n", "@@ -1,2 +1,2 @@\n a\n-b\n+c\n")


def test_headers_before_the_first_hunk_are_ignored():
    diff = "diff --git a/f b/f\nindex 1..2 100644\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-line 1\n+one\n"
    assert apply(OLD, diff).startswith("one\nline 2\n")


@pytest.mark.parametrize("diff,hunk", [
    ("", None),
    ("--- a/f\n+++ b/f\n", None),
    ("@@ -1,2 +1,2 @@\n-line 1\n+one\n", 1),                       # ends early
    ("@@ -1,1 +1,1 @@\n-line 1\n-line 2\n+one\n", 1),              # more than the header says
    ("@@ -1,1 +1,1 @@\n*line 1\n+one\n", 1),
    ("@@ -x +1 @@\n-line 1\n+one\n", 1),
    ("@@ -1 +1 @@\n-line 1\n+one\n@@ -3 +3 @@\n-line 3\n", 2),
    ("@@ -1 +1 @@\n-line 1\n+one\n--- a/g\n", ...),            # either way
    ("@@ -1 +1 @@\n-line 1\n+one\nstray\n@@ -3 +3 @@\n-line 3\n+3\n", ...),
])
def test_malformed(diff, hunk):
    with pytest.raises(PatchError) as e:
        apply(OLD, diff)
    if hunk is not ...:
        assert e.value.hunk == hunk
