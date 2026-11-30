#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""零依赖配置中心（Python 3.13 标准库）。

优先级：系统环境变量 > 项目根目录 .env > default
- 项目根目录：BOT_BASE_DIR 环境变量，否则本文件所在目录
- required=True 且缺失 → 抛 RuntimeError（Fail-Closed）
"""
from __future__ import annotations

import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_CACHE = {"key": None, "data": {}}


def project_root() -> str:
    root = os.environ.get("BOT_BASE_DIR") or BASE_DIR
    return os.path.abspath(os.path.expanduser(root))


def _env_file() -> str:
    return os.path.join(project_root(), ".env")


def _parse_env_line(line: str):
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    if line[:7].lower() == "export ":
        line = line[7:].lstrip()
    if "=" not in line:
        return None
    k, v = line.split("=", 1)
    k = k.strip()
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
        v = v[1:-1]
    if not k:
        return None
    return k, v


def load_env_file(path: str | None = None) -> dict:
    """读取并缓存 .env（按 mtime 失效）。"""
    p = path or _env_file()
    try:
        key = (os.path.abspath(p), os.path.getmtime(p))
    except OSError:
        _CACHE["key"], _CACHE["data"] = None, {}
        return {}
    if _CACHE["key"] == key:
        return dict(_CACHE["data"])
    data = {}
    try:
        with open(p, encoding="utf-8-sig") as f:
            for line in f:
                kv = _parse_env_line(line)
                if kv:
                    data[kv[0]] = kv[1]
    except OSError:
        data = {}
    _CACHE["key"], _CACHE["data"] = key, dict(data)
    return data


def get_env(key: str, default: str | None = None, required: bool = False) -> str | None:
    """环境变量 > .env > default。"""
    val = os.environ.get(key)
    if val is None or val == "":
        val = load_env_file().get(key)
    if val is None or val == "":
        val = default
    if required and (val is None or val == ""):
        raise RuntimeError("缺少必需配置: %s（请设置环境变量或 .env）" % key)
    return val


def get_path(key: str, default: str | None = None, required: bool = False) -> str:
    """取路径：相对路径按项目根解析，支持 ~ 展开。"""
    val = get_env(key, default=default, required=required)
    if val is None or val == "":
        return ""
    val = os.path.expanduser(str(val))
    if not os.path.isabs(val):
        val = os.path.join(project_root(), val)
    return os.path.abspath(val)
