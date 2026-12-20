import pytest

from patchlib import PatchError, apply

OLD = "".join(f"line {i}\n" for i in range(1, 21))


def test_one_hunk():
    diff = """--- a/f
+++ b/f
@@ -3,3 +3,3 @@
 line 3
-line 4
+LINE FOUR
 line 5
"""
    assert apply(OLD, diff) == OLD.replace("line 4\n", "LINE FOUR\n")


def test_two_hunks_add_and_remove():
    diff = """@@ -1,2 +1,3 @@
 line 1
+inserted
 line 2
@@ -10,3 +11,2 @@
 line 10
-line 11
 line 12
"""
    want = OLD.replace("line 1\n", "line 1\ninserted\n").replace("line 11\n", "")
    assert apply(OLD, diff) == want


def test_found_where_it_moved():
    shifted = "new top\nmore\n" + OLD
    diff = """@@ -5,3 +5,3 @@
 line 5
-line 6
+six
 line 7
"""
    assert apply(shifted, diff) == shifted.replace("line 6\n", "six\n")


def test_a_hunk_that_does_not_apply():
    diff = """@@ -3,3 +3,3 @@
 line 3
-line 4
+x
 line 5
@@ -8,3 +8,3 @@
 nope
-line 9
+y
 line 10
"""
    with pytest.raises(PatchError) as e:
        apply(OLD, diff)
    assert e.value.hunk == 2
