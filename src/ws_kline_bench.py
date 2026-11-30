#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ws_kline_bench.py — 旁路压测：Binance WebSocket 与 REST 的 1m K 线闭合延迟对比。

只读脚本：
- 不修改任何现有文件，不触碰实盘 bot / 看板；
- 通过本机 HTTP 代理（config_env 的 PROXY_PORT）建立 TLS WebSocket；
- 同时订阅 btcusdt@kline_1m / ethusdt@kline_1m；
- 每个整分钟边界后高频轮询 data-api.binance.vision REST K 线；
- 采集 6 个连续边界（12 个样本），输出逐样本表格与 P50/P95/Max。

用法：python ws_kline_bench.py [--boundaries 6] [--out ws_bench_report.json]
"""
from __future__ import annotations

import base64
import json
import os
import queue
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import config_env as CE  # noqa: E402

PROXY_HOST = "127.0.0.1"
PROXY_PORT = int(CE.get_env("PROXY_PORT", default="7897") or 7897)
WS_HOST = CE.get_env("WS_HOST", default="stream.binance.com")
WS_PORT = int(CE.get_env("WS_PORT", default="9443") or 9443)
REST_BASE = CE.get_env("REST_BASE", default="https://data-api.binance.vision")
SYMBOLS = [("btcusdt", "BTCUSDT"), ("ethusdt", "ETHUSDT")]
BOUNDARIES = 6
REST_POLL_MS = 100
MAX_WAIT_AFTER_BOUNDARY_MS = 8000


def now_ms() -> int:
    return int(time.time() * 1000)


class WsClient(threading.Thread):
    """极简 RFC6455 客户端（经 HTTP 代理），只处理 text/ping/close。"""

    def __init__(self, streams):
        super().__init__(daemon=True)
        self.streams = streams
        self.events = queue.Queue()
        self.connected = threading.Event()
        self.stop_flag = threading.Event()
        self.reconnects = 0
        self.connects = 0
        self.connect_ms = None
        self.sock = None

    def _connect(self):
        t0 = time.time()
        s = socket.create_connection((PROXY_HOST, PROXY_PORT), timeout=15)
        req = "CONNECT %s:%d HTTP/1.1\r\nHost: %s:%d\r\n\r\n" % (WS_HOST, WS_PORT, WS_HOST, WS_PORT)
        s.sendall(req.encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = s.recv(4096)
            if not chunk:
                raise ConnectionError("proxy CONNECT failed")
            resp += chunk
        if b" 200 " not in resp.split(b"\r\n")[0]:
            raise ConnectionError(resp.split(b"\r\n")[0].decode(errors="replace"))
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ss = ctx.wrap_socket(s, server_hostname=WS_HOST)
        key = base64.b64encode(os.urandom(16)).decode()
        path = "/stream?streams=" + "/".join(self.streams)
        hs = ("GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
              "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\nUser-Agent: ws-kline-bench\r\n\r\n"
              % (path, WS_HOST, WS_PORT, key))
        ss.sendall(hs.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = ss.recv(4096)
            if not chunk:
                raise ConnectionError("ws handshake EOF")
            buf += chunk
        if b" 101 " not in buf.split(b"\r\n")[0]:
            raise ConnectionError(buf.split(b"\r\n")[0].decode(errors="replace"))
        self.sock = ss
        self.connects += 1
        self.connect_ms = round((time.time() - t0) * 1000, 1)
        self.connected.set()

    def _send_frame(self, opcode, payload=b""):
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        header = bytes([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header += bytes([0x80 | n])
        elif n < 65536:
            header += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            header += bytes([0x80 | 127]) + struct.pack(">Q", n)
        self.sock.sendall(header + mask + masked)

    def _read_exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("ws closed")
            buf += chunk
        return buf

    def run(self):
        backoff = 1.0
        while not self.stop_flag.is_set():
            try:
                self._connect()
                backoff = 1.0
                while not self.stop_flag.is_set():
                    h = self._read_exact(2)
                    opcode = h[0] & 0x0F
                    ln = h[1] & 0x7F
                    if ln == 126:
                        ln = struct.unpack(">H", self._read_exact(2))[0]
                    elif ln == 127:
                        ln = struct.unpack(">Q", self._read_exact(8))[0]
                    data = self._read_exact(ln) if ln else b""
                    if opcode == 1:
                        self.events.put((now_ms(), data.decode("utf-8", "replace")))
                    elif opcode == 8:
                        raise ConnectionError("server close")
                    elif opcode == 9:
                        self._send_frame(10, data)
            except Exception:
                self.connected.clear()
                if self.stop_flag.is_set():
                    break
                self.reconnects += 1
                time.sleep(backoff)
                backoff = min(backoff * 2, 10.0)

    def close(self):
        self.stop_flag.set()
        try:
            if self.sock:
                self.sock.close()
        except Exception:
            pass


def rest_proxy_opener():
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": "http://%s:%d" % (PROXY_HOST, PROXY_PORT),
                                     "https": "http://%s:%d" % (PROXY_HOST, PROXY_PORT)}))


def rest_poll_boundary(symbol, open_time, deadline_ms, out, opener):
    """边界后高频轮询，记录首次出现该 1m K 线的时间与收盘价。"""
    url = ("%s/api/v3/klines?symbol=%s&interval=1m&startTime=%d&limit=1"
           % (REST_BASE, symbol.upper(), open_time))
    first = None
    close = None
    while now_ms() < deadline_ms:
        try:
            with opener.open(url, timeout=6) as r:
                rows = json.loads(r.read().decode("utf-8"))
            if rows and int(rows[0][0]) == open_time:
                first = now_ms()
                close = float(rows[0][4])
                break
        except Exception:
            pass
        time.sleep(REST_POLL_MS / 1000.0)
    out[symbol] = (first, close)


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    f = int(k)
    c = min(f + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def main():
    n_bound = BOUNDARIES
    for i, a in enumerate(sys.argv):
        if a == "--boundaries" and i + 1 < len(sys.argv):
            n_bound = int(sys.argv[i + 1])
    streams = ["%s@kline_1m" % s for s, _ in SYMBOLS]
    ws = WsClient(streams)
    ws.start()
    if not ws.connected.wait(20):
        print("WS 连接失败：代理 %s:%d → %s:%d" % (PROXY_HOST, PROXY_PORT, WS_HOST, WS_PORT))
        return 1
    print("WS 已连接：%s:%d（握手 %.0f ms，代理 %d）" % (WS_HOST, WS_PORT, ws.connect_ms, PROXY_PORT))

    opener = rest_proxy_opener()
    ws_events = {}     # (symbol, boundary) -> (arrival_ms, close)
    rest_res = {}      # (symbol, boundary) -> (first_ms, close)
    start_boundary = ((now_ms() // 60000) + 1) * 60000

    for i in range(n_bound):
        boundary = start_boundary + i * 60000
        open_time = boundary - 60000
        while now_ms() < boundary - 300:
            time.sleep(0.02)
        threads = []
        for sym, _ in SYMBOLS:
            holder = {}
            t = threading.Thread(target=lambda s=sym, o=open_time, d=boundary + MAX_WAIT_AFTER_BOUNDARY_MS,
                                 h=holder: rest_poll_boundary(s, o, d, h, opener), daemon=True)
            t.start(); threads.append((sym, t, holder))
        # 等待该边界的 WS 事件与 REST 结果
        end_wait = boundary + MAX_WAIT_AFTER_BOUNDARY_MS
        while now_ms() < end_wait:
            while not ws.events.empty():
                ts, raw = ws.events.get()
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                k = ((msg.get("data") or {}).get("k") or {})
                if not k.get("x"):
                    continue
                sym = (msg.get("data") or {}).get("s", "").lower()
                key = (sym, int(k.get("t", 0)) + 60000)
                if key not in ws_events:
                    ws_events[key] = (ts, float(k.get("c")))
            if all(h.get(s) and h[s][0] for s, _, h in threads):
                break
            time.sleep(0.02)
        for sym, t, h in threads:
            t.join(timeout=0.1)
            if h.get(sym):
                rest_res[(sym, boundary)] = h[sym]

    ws.close()
    time.sleep(0.2)

    rows = []
    for i in range(n_bound):
        boundary = start_boundary + i * 60000
        for sym, label in SYMBOLS:
            key = (sym, boundary)
            w = ws_events.get(key)
            r = rest_res.get(key)
            ws_d = (w[0] - boundary) if w else None
            rest_d = (r[0] - boundary) if r and r[0] else None
            same = (w and r and r[1] is not None and abs(w[1] - r[1]) < 1e-9)
            rows.append({"boundary": boundary, "symbol": label,
                         "ws_delay_ms": ws_d, "rest_delay_ms": rest_d,
                         "saving_ms": (rest_d - ws_d) if (ws_d is not None and rest_d is not None) else None,
                         "close_match": bool(same),
                         "ws_close": w[1] if w else None,
                         "rest_close": r[1] if r else None})

    print("\n边界时间            标的    ws_delay   rest_delay   节省ms   收盘一致")
    for r in rows:
        bt = time.strftime("%H:%M", time.localtime(r["boundary"] / 1000))
        print("%-18s %-6s %8s %11s %8s   %s" % (
            bt, r["symbol"],
            "-" if r["ws_delay_ms"] is None else "%dms" % r["ws_delay_ms"],
            "-" if r["rest_delay_ms"] is None else "%dms" % r["rest_delay_ms"],
            "-" if r["saving_ms"] is None else "%d" % r["saving_ms"],
            "OK" if r["close_match"] else "MISMATCH"))

    ws_d = [r["ws_delay_ms"] for r in rows if r["ws_delay_ms"] is not None]
    rest_d = [r["rest_delay_ms"] for r in rows if r["rest_delay_ms"] is not None]
    sav = [r["saving_ms"] for r in rows if r["saving_ms"] is not None]
    print("\n汇总：样本 %d | WS P50=%s P95=%s Max=%s | REST P50=%s P95=%s Max=%s | 平均节省 %s ms" % (
        len(rows),
        "%.0f" % pct(ws_d, 0.5) if ws_d else "-", "%.0f" % pct(ws_d, 0.95) if ws_d else "-",
        "%d" % max(ws_d) if ws_d else "-",
        "%.0f" % pct(rest_d, 0.5) if rest_d else "-", "%.0f" % pct(rest_d, 0.95) if rest_d else "-",
        "%d" % max(rest_d) if rest_d else "-",
        "%.0f" % (sum(sav) / len(sav)) if sav else "-"))
    print("收盘价一致：%d/%d | WS 重连 %d 次 | 连接 %d 次" % (
        sum(1 for r in rows if r["close_match"]), len(rows), ws.reconnects, ws.connects))

    out = {"host": WS_HOST, "port": WS_PORT, "proxy_port": PROXY_PORT,
           "samples": rows, "reconnects": ws.reconnects, "connects": ws.connects,
           "ws_p50": pct(ws_d, 0.5), "ws_p95": pct(ws_d, 0.95), "ws_max": max(ws_d) if ws_d else None,
           "rest_p50": pct(rest_d, 0.5), "rest_p95": pct(rest_d, 0.95),
           "rest_max": max(rest_d) if rest_d else None,
           "avg_saving": (sum(sav) / len(sav)) if sav else None,
           "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
    with open(os.path.join(BASE, "ws_bench_report.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("报告已写入 ws_bench_report.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
