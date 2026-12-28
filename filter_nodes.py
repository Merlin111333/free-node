#!/usr/bin/env python3
"""逐个检测 clash.yaml 节点对主流网站的可用性，只保留能访问的。

检测顺序：先 Google(generate_204)，通过后再测 YouTube / ChatGPT / X。
全部通过才保留。结果写回 clash.yaml（同步修剪分组），统计写 filter-stats.json。
Merlin 2026-12-28 要求。
"""
import copy
import json
import os
import subprocess
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import yaml

BASE = os.path.dirname(os.path.abspath(__file__))
MIHOMO = os.environ.get("MIHOMO_BIN", os.path.join(BASE, "bin", "mihomo"))
SITES = [
    ("google", "https://www.gstatic.com/generate_204"),
    ("youtube", "https://www.youtube.com/generate_204"),
    ("chatgpt", "https://chatgpt.com/favicon.ico"),
    ("x", "https://x.com/favicon.ico"),
]
TIMEOUT_MS = int(os.environ.get("FILTER_TIMEOUT_MS","8000"))
CONCURRENCY = int(os.environ.get("FILTER_CONCURRENCY","30"))


def main():
    cfg = yaml.safe_load(open(os.path.join(BASE, "clash.yaml")))
    proxies = cfg["proxies"]
    print(f"total nodes: {len(proxies)}", flush=True)

    egress = None
    proxy_env = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    if proxy_env:
        u = urlparse(proxy_env)
        egress = {"name": "__egress", "type": "http", "server": u.hostname,
                  "port": u.port, "username": u.username,
                  "password": u.password}
    test = []
    for i, p in enumerate(proxies):
        q = copy.deepcopy(p)
        q["name"] = f"T{i}"
        if egress and q["type"] not in ("hysteria", "hysteria2"):
            q["dialer-proxy"] = "__egress"
        test.append(q)
    tcfg = {"mixed-port": 17891, "allow-lan": False, "mode": "global",
            "log-level": "warning", "external-controller": "127.0.0.1:19091",
            "dns": {"enable": True, "enhanced-mode": "fake-ip",
                    "nameserver": ["223.5.5.5", "8.8.8.8"]},
            "proxies": ([egress] if egress else []) + test,
            "proxy-groups": [{"name": "GLOBAL", "type": "select",
                              "proxies": [q["name"] for q in test]}],
            "rules": ["MATCH,GLOBAL"]}
    cfg_path = "/tmp/node-filter-test.yaml"
    open(cfg_path, "w").write(yaml.safe_dump(tcfg, allow_unicode=True))
    proc = subprocess.Popen([MIHOMO, "-f", cfg_path],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    local = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        time.sleep(3)

        def delay(args):
            i, url = args
            u = (f"http://127.0.0.1:19091/proxies/T{i}/delay?url="
                 + urllib.parse.quote(url) + f"&timeout={TIMEOUT_MS}")
            try:
                with local.open(u, timeout=TIMEOUT_MS / 1000 + 4) as r:
                    return i, json.load(r).get("delay")
            except Exception:
                return i, None

        # 源头实测豁免：haiwanai 每日实测筛选，其节点直接保留不复测
            exempt = set()
            try:
                req = urllib.request.Request(
                    "https://raw.githubusercontent.com/haiwanai/free-nodes/main/sub.yaml",
                    headers={"User-Agent": "muse"})
                src = yaml.safe_load(urllib.request.urlopen(req, timeout=30))
                def key(q):
                    return (q.get("type"), str(q.get("server", "")).lower(),
                            q.get("port"), str(q.get("uuid", "")),
                            str(q.get("password", "")))
                tested = {key(q) for q in src.get("proxies", [])}
                exempt = {i for i, q in enumerate(proxies) if key(q) in tested}
                print(f"haiwanai source-tested exempt: {len(exempt)}", flush=True)
            except Exception as e:
                print("haiwanai fetch failed, no exemption:", e, flush=True)

            alive = [i for i in range(len(proxies)) if i not in exempt]
        per_site = {}
        delays = {}
        for site, url in SITES:
            with ThreadPoolExecutor(CONCURRENCY) as ex:
                res = dict(ex.map(delay, [(i, url) for i in alive]))
            passed = [i for i in alive if res.get(i)]
            # 失败的低并发重试一次，减少误杀
            failed = [i for i in alive if not res.get(i)]
            if failed:
                with ThreadPoolExecutor(10) as ex:
                    retry = dict(ex.map(delay, [(i, url) for i in failed]))
                passed += [i for i in failed if retry.get(i)]
                res.update({i: d for i, d in retry.items() if d})
            per_site[site] = len(passed)
            if site == "google":
                delays = {i: res[i] for i in passed}
            print(f"{site}: {len(passed)}/{len(alive)} passed", flush=True)
            alive = sorted(passed)
            if not alive:
                break
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        if os.path.exists(cfg_path):
            os.remove(cfg_path)

    if not alive:
        raise SystemExit("no nodes passed, keep old clash.yaml")
    alive = sorted(exempt) + alive
    alive.sort(key=lambda i: delays.get(i) or 99999)
    keep = [proxies[i] for i in alive]
    keep_names = {p["name"] for p in keep}
    cfg["proxies"] = keep
    for g in cfg.get("proxy-groups", []):
        g["proxies"] = [n for n in g.get("proxies", [])
                        if n in keep_names or n in
                        {x["name"] for x in cfg["proxy-groups"]}
                        or n in ("DIRECT", "REJECT")]
    # 去掉空的地区分组及其引用
    empty = {g["name"] for g in cfg["proxy-groups"] if not g["proxies"]}
    cfg["proxy-groups"] = [g for g in cfg["proxy-groups"]
                           if g["name"] not in empty]
    for g in cfg["proxy-groups"]:
        g["proxies"] = [n for n in g["proxies"] if n not in empty]
    open(os.path.join(BASE, "clash.yaml"), "w").write(
        yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False))
    stats = {"total": len(proxies), "per_site_passed": per_site,
             "kept": len(keep), "source_tested_exempt": len(exempt),
             "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    open(os.path.join(BASE, "filter-stats.json"), "w").write(
        json.dumps(stats, ensure_ascii=False, indent=2))
    print(json.dumps(stats, ensure_ascii=False))


if __name__ == "__main__":
    main()
