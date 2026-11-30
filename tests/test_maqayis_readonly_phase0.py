# -*- coding: utf-8 -*-
"""Phase 0 (2026-11-30): every code path that reads maqayis.db opens it read-only.

1. Static guard: in every .py file of this repo that names maqayis, each sqlite3.connect(...) call must
   carry mode=ro. Counter-case: the same checker flags a planted read-write call.
2. Runtime: the query paths (arabic_net_api.roots._embedded_text, noun_root_corrector.load_maqayis_index)
   are run on a temporary copy, and the connection they open must refuse writes.
The real maqayis.db is never opened for writing here.
"""
import os
import re
import sqlite3
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CALL = re.compile(r"sqlite3\.connect\((.*)")
SKIP_DIRS = {".git", "__pycache__"}


def offending_calls(text):
    """Return connect(...) lines that do not open read-only."""
    return [m.group(0) for m in CALL.finditer(text) if "mode=ro" not in m.group(1)]


def maqayis_files():
    for root, dirs, files in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith("_pre_")]
        for f in files:
            if f.endswith(".py") and f != os.path.basename(__file__):
                p = os.path.join(root, f)
                try:
                    t = open(p, encoding="utf-8").read()
                except (UnicodeDecodeError, OSError):
                    continue
                if "maqayis" in t.lower() and "sqlite3.connect" in t:
                    yield p, t


class StaticGuard(unittest.TestCase):
    def test_every_maqayis_connect_is_read_only(self):
        bad = {}
        for p, t in maqayis_files():
            off = offending_calls(t)
            if off:
                bad[os.path.relpath(p, REPO)] = off
        self.assertEqual(bad, {}, "read-write sqlite3.connect in files that use maqayis.db")

    def test_counter_case_checker_flags_read_write(self):
        self.assertEqual(len(offending_calls("con = sqlite3.connect(MAQAYIS_DB)\n")), 1)
        self.assertEqual(offending_calls('sqlite3.connect("file:" + p + "?mode=ro", uri=True)'), [])


def _temp_db(d):
    p = os.path.join(d, "maqayis.db")
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE entries(id INTEGER PRIMARY KEY, root_display TEXT, body_text TEXT)")
    con.execute("INSERT INTO entries VALUES (1, 'كتب', 'الكاف والتاء والباء أصل صحيح')")
    con.commit()
    con.close()
    return p


class Runtime(unittest.TestCase):
    def _record(self):
        opened, real = [], sqlite3.connect

        def spy(*a, **k):
            c = real(*a, **k)
            opened.append((a, k, c))
            return c
        return opened, real, spy

    def _assert_read_only(self, con):
        with self.assertRaises(sqlite3.OperationalError) as cm:
            con.execute("INSERT INTO entries(id) VALUES (99)")
        self.assertIn("readonly", str(cm.exception).lower())

    def test_noun_root_corrector_index_is_read_only(self):
        # loaded from its file, not via sys.path: a top-level `engines` package would shadow other repos'
        # `engines` for the rest of the test run (known clash; see the hub's AGENT_HANDOFF traps)
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_nrc_phase0", os.path.join(REPO, "word_tree", "engines", "noun_root_corrector.py"))
        nrc = importlib.util.module_from_spec(spec)
        sys.modules["_nrc_phase0"] = nrc          # dataclasses needs the module registered
        spec.loader.exec_module(nrc)
        with tempfile.TemporaryDirectory() as d:
            p = _temp_db(d)
            before = open(p, "rb").read()
            opened, real, spy = self._record()
            sqlite3.connect = spy
            try:
                idx = nrc.load_maqayis_index(p)
            finally:
                sqlite3.connect = real
            self.assertIn("كتب", idx.raw)
            self.assertEqual(len(opened), 1)
            a, k, _ = opened[0]          # closing() already closed it, so check the arguments it was opened with
            self.assertIn("mode=ro", a[0])
            self.assertTrue(k.get("uri"))
            self.assertEqual(open(p, "rb").read(), before)

    def test_roots_embedded_text_is_read_only(self):
        from arabic_net_api import roots
        with tempfile.TemporaryDirectory() as d:
            p = _temp_db(d)
            before = open(p, "rb").read()
            opened, real, spy = self._record()
            old = roots.MAQAYIS_DB
            roots.MAQAYIS_DB = p
            sqlite3.connect = spy
            try:
                txt = roots._embedded_text(1, 0, 20)
            finally:
                sqlite3.connect = real
                roots.MAQAYIS_DB = old
            self.assertTrue(txt.startswith("الكاف"))
            self.assertEqual(len(opened), 1)
            self._assert_read_only(opened[0][2])
            opened[0][2].close()
            self.assertEqual(open(p, "rb").read(), before)


if __name__ == "__main__":
    unittest.main()
