#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
手机通知模块（国内可用，无需VPN）
支持: 企业微信机器人 / 钉钉机器人 / PushPlus / Bark(iOS) / Server酱
配置: 同目录 notify_config.json
{
  "enabled": true,
  "provider": "wecom",        # wecom / dingtalk / pushplus / bark / serverchan
  "webhook": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx",
  "token": ""                 # pushplus token / bark key / serverchan sendkey
}
"""
import json, os, time, hmac, hashlib, base64, urllib.request, urllib.parse, re
try:
    import config_env as CE
except Exception:  # 兼容独立运行
    class CE:  # type: ignore
        @staticmethod
        def get_env(k, default=None, required=False):
            v = os.environ.get(k)
            return v if v else default

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_F = os.path.join(BASE, "notify_config.json")
AUDIT_F = os.path.join(BASE, "notify_log_all.jsonl")
_LAST = {}
_DEDUP_SEC = 20

def load_config():
    """notify_config.json 为底，环境变量/.env 覆盖（密钥不落代码）。"""
    try:
        with open(CONFIG_F, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {"enabled": True, "provider": "wecom", "webhook": "", "token": ""}
    cfg["provider"] = CE.get_env("NOTIFY_PROVIDER", default=cfg.get("provider") or "wecom") or "wecom"
    cfg["webhook"] = CE.get_env("WECOM_WEBHOOK", default=cfg.get("webhook") or "") or ""
    cfg["token"] = CE.get_env("NOTIFY_TOKEN", default=cfg.get("token") or "") or ""
    cfg["topic"] = CE.get_env("NTFY_TOPIC", default=cfg.get("topic") or "") or ""
    cfg["secret"] = CE.get_env("DINGTALK_SECRET", default=cfg.get("secret") or "") or ""
    if cfg.get("webhook") or cfg.get("token"):
        cfg["enabled"] = True
    return cfg


def _endpoint(key, default):
    return CE.get_env(key, default=default) or default

def _audit(title,ok,err=""):
    try:
        with open(AUDIT_F,"a",encoding="utf-8") as f:
            f.write(json.dumps({"ts":time.time(),"title":title,"ok":ok,"error":err[:200]},ensure_ascii=False)+"\n")
    except Exception:
        pass

def _post_json(url, payload, timeout=10):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "ignore")
        except Exception:
            if attempt >= 4: raise
            time.sleep(0.5 + attempt * 0.8)

def _post_form(url, data, timeout=10):
    body = urllib.parse.urlencode(data).encode("utf-8")
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "ignore")
        except Exception:
            if attempt >= 2: raise
            time.sleep(0.4)

STATUS_PAT = re.compile(
    r"已挂单[，,]?\s*等成交|立即吃单成交|"
    r"未成交|已成交|部分成交|待成交|成交(?!价|金额|份数|量)|"
    r"已挂单|挂单|已撤单|撤单|已平仓|平仓(?!价)|已止损|止损(?!价)|"
    r"已结算|结算中|已赎回|赎回失败|已过期|已取消|已关闭|持仓中|跳过|失败|成功|赢|输|"
    r"\b(?:FILLED|CANCELLED|CANCELED|SUBMITTED|PENDING|PARTIALLY_FILLED|EXPIRED|FAILED|WIN|LOSS|SKIP|ABORT|OPEN|CLOSED)\b",
    re.IGNORECASE)

def _colorize(text):
    return STATUS_PAT.sub(lambda m: f'<font color="warning">{m.group(0)}</font>', text)

def send(title: str, body: str):
    key = title + "\n" + body
    now = time.time()
    if _LAST.get(key) and now - _LAST[key] < _DEDUP_SEC:
        print("[notify] duplicate suppressed")
        return True
    _LAST[key] = now
    cfg = load_config()
    if not cfg.get("enabled"):
        print("[notify] disabled")
        return False
    provider = (cfg.get("provider") or "").lower()
    text = (title + "\n" + body)[:3500]
    try:
        if provider == "wecom":
            url = cfg.get("webhook", "")
            if not url: return False
            md = _colorize(text)
            resp = _post_json(url, {"msgtype": "markdown", "markdown": {"content": md}})
            ok=False
            try:
                j = json.loads(resp)
                ok=(j.get("errcode") in (0, "0", None))
                if not ok: print("[notify] wecom markdown rejected:", j.get("errcode"), j.get("errmsg"))
            except Exception:
                print("[notify] wecom response:", resp[:200])
            if not ok:
                resp = _post_json(url, {"msgtype": "text", "text": {"content": text}})
                try:
                    j = json.loads(resp)
                    if j.get("errcode") not in (0, "0", None):
                        print("[notify] wecom rejected:", j.get("errcode"), j.get("errmsg"))
                        return False
                except Exception:
                    print("[notify] wecom response:", resp[:200])
        elif provider == "dingtalk":
            url = cfg.get("webhook", "")
            if not url: return False
            secret = cfg.get("secret", "")
            if secret:
                ts = str(int(time.time() * 1000))
                string_to_sign = ts + "\n" + secret
                h = hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha256).digest()
                sign = urllib.parse.quote_plus(base64.b64encode(h))
                url = url + ("&" if "?" in url else "?") + "timestamp=" + ts + "&sign=" + sign
            resp = _post_json(url, {"msgtype": "text", "text": {"content": text}})
            try:
                j = json.loads(resp)
                if j.get("errcode") not in (0, "0", None):
                    print("[notify] dingtalk rejected:", resp[:200]); return False
            except Exception:
                pass
        elif provider == "ntfy":
            topic = cfg.get("topic", "")
            if not topic: return False
            req = urllib.request.Request(_endpoint("NTFY_BASE", "https://ntfy.sh").rstrip("/") + "/" + topic, data=body.encode("utf-8"),
                                         headers={"Title": "BTC signal", "Priority": "high", "Tags": "bell"})
            urllib.request.urlopen(req, timeout=10).read()
        elif provider == "pushplus":
            token = cfg.get("token", "")
            if not token: return False
            resp = _post_form(_endpoint("PUSHPLUS_URL", "https://www.pushplus.plus/send"),
                              {"token": token, "title": title, "content": body, "template": "txt"})
            try:
                j = json.loads(resp)
                if str(j.get("code")) != "200":
                    print("[notify] pushplus rejected:", j.get("code"), j.get("msg"))
                    return False
            except Exception:
                print("[notify] pushplus response:", resp[:200])
        elif provider == "bark":
            key = cfg.get("token", "")
            if not key: return False
            url = "%s/%s/%s/%s" % (_endpoint("BARK_BASE", "https://api.day.app").rstrip("/"),
                                   key, urllib.parse.quote(title), urllib.parse.quote(body))
            urllib.request.urlopen(url, timeout=10).read()
        elif provider == "serverchan":
            key = cfg.get("token", "")
            if not key: return False
            _post_form("%s/%s.send" % (_endpoint("SERVERCHAN_BASE", "https://sctapi.ftqq.com").rstrip("/"), key),
                       {"title": title, "desp": body})
        else:
            print("[notify] unknown provider", provider)
            return False
        print("[notify] sent via", provider)
        _audit(title,True)
        return True
    except Exception as e:
        print("[notify] failed:", str(e)[:120])
        _audit(title,False,str(e))
        return False

if __name__ == "__main__":
    cfg = load_config()
    if not cfg.get("token") and not cfg.get("webhook"):
        print("请先填写 notify_config.json")
    else:
        send("BTC dry-run 测试", "这是一条测试消息")
