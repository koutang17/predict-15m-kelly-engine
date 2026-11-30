# --- export_oss_repo: 路径引导（自动生成）---
import os as _os, sys as _sys, unittest as _unittest
_SRC = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "src")
_sys.path.insert(0, _SRC)
_os.environ.setdefault("BOT_BASE_DIR", _SRC)
# --- end bootstrap ---
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests_config_env.py — 配置中心与脱敏治理单测"""
import importlib
import os
import re
import sys
import tempfile
import unittest

LIVE = _SRC
sys.path.insert(0, LIVE)
import config_env as CE


class TestConfigEnv(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cfg_")
        os.environ["BOT_BASE_DIR"] = self.tmp
        CE.load_env_file()          # 刷新缓存
        self.env_file = os.path.join(self.tmp, ".env")

    def tearDown(self):
        os.environ.pop("BOT_BASE_DIR", None)
        os.environ.pop("CFG_TEST_KEY", None)
        CE.load_env_file()

    def _write(self, text):
        with open(self.env_file, "w", encoding="utf-8") as f:
            f.write(text)
        CE._CACHE["key"] = None

    def test_env_overrides_dotenv(self):
        self._write("CFG_TEST_KEY=from_dotenv\n")
        self.assertEqual(CE.get_env("CFG_TEST_KEY"), "from_dotenv")
        os.environ["CFG_TEST_KEY"] = "from_system"
        self.assertEqual(CE.get_env("CFG_TEST_KEY"), "from_system")

    def test_dotenv_parsing_comments_quotes_export(self):
        self._write("# 注释行\n\nCFG_TEST_KEY='v1'\nexport CFG_TEST_KEY2=\"v2\"\nBADLINE\n")
        self.assertEqual(CE.load_env_file().get("CFG_TEST_KEY"), "v1")
        self.assertEqual(CE.load_env_file().get("CFG_TEST_KEY2"), "v2")

    def test_required_missing_raises(self):
        self._write("")
        with self.assertRaises(RuntimeError):
            CE.get_env("CFG_NOT_EXIST_KEY", required=True)

    def test_default_and_path(self):
        self._write("")
        self.assertEqual(CE.get_env("CFG_NOT_EXIST_KEY", default="dft"), "dft")
        self.assertEqual(CE.get_path("CFG_NOT_EXIST_KEY", default="sub/dir"), os.path.join(self.tmp, "sub", "dir"))


class TestNoSecretsInCode(unittest.TestCase):
    """静态防泄漏：目标文件不得含真实企微 key 或 D 盘 deepseek 字面量"""

    FILES = ["notify.py", "dashboard_server.py", "update_kelly_daily.py", "watchdog.py"]
    WECOM_KEY = re.compile(r"key=[A-Za-z0-9\-]{25,}")

    def test_no_hardcoded_windows_path(self):
        for fn in self.FILES:
            p = os.path.join(LIVE, fn)
            if not os.path.exists(p):
                self.skipTest(fn + " 不存在")
            text = open(p, encoding="utf-8", errors="replace").read()
            self.assertNotIn(("D:" + chr(92) + "deepseek"), text, fn + " 仍含硬编码路径")

    def test_no_real_wecom_key(self):
        for fn in self.FILES + [".env.example"]:
            p = os.path.join(LIVE, fn)
            if not os.path.exists(p):
                continue
            text = open(p, encoding="utf-8", errors="replace").read()
            self.assertIsNone(self.WECOM_KEY.search(text), fn + " 疑似含真实企微 key")

    def test_env_example_uses_placeholders(self):
        p = os.path.join(LIVE, ".env.example")
        if not os.path.exists(p):
            self.skipTest(".env.example 不存在")
        text = open(p, encoding="utf-8").read()
        self.assertIn("CHANGE_ME", text)
        self.assertIn("YOUR_WECOM_KEY", text)
        self.assertNotIn(("D:" + chr(92) + "deepseek"), text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
