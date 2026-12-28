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
TIMEOUT_MS = 4000
CONCURRENCY = 150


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

        def run_round(tasks, conc):
            with ThreadPoolExecutor(conc) as ex:
                return dict(ex.map(delay, tasks))

        # 阶段1：Google 先行淘汰死节点（generate_204 最快），高并发+短超时
        g_url = dict(SITES)["google"]
        res = run_round([(i, g_url) for i in alive], CONCURRENCY)
        passed = [i for i in alive if res.get(i)]
        failed = [i for i in alive if not res.get(i)]
        if failed:  # 重试也用高并发，避免低并发重试成为瓶颈
            retry = run_round([(i, g_url) for i in failed], CONCURRENCY)
            passed += [i for i in failed if retry.get(i)]
            res.update({i: d for i, d in retry.items() if d})
        per_site["google"] = len(passed)
        delays = {i: res[i] for i in passed}
        print(f"google: {len(passed)}/{len(alive)} passed", flush=True)
        alive = sorted(passed)

        # 阶段2：存活节点对其余三站并行检测（任务级并行，不再逐站串行）
        rest = [(s, u) for s, u in SITES if s != "google"]
        if alive and rest:
            tasks = [(i, u) for i in alive for _, u in rest]
            # delay() 返回 (i, delay)，多站同 i 会互相覆盖，改用带站点的包装
            def delay_site(args):
                i, site, url = args
                _, d = delay((i, url))
                return (i, site), d
            with ThreadPoolExecutor(CONCURRENCY) as ex:
                res2 = dict(ex.map(delay_site,
                                   [(i, s, u) for i in alive for s, u in rest]))
            miss = [(i, s, u) for i in alive for s, u in rest
                    if not res2.get((i, s))]
            if miss:
                with ThreadPoolExecutor(CONCURRENCY) as ex:
                    retry2 = dict(ex.map(delay_site, miss))
                res2.update({k: v for k, v in retry2.items() if v})
            for s, _ in rest:
                per_site[s] = sum(1 for i in alive if res2.get((i, s)))
                print(f"{s}: {per_site[s]}/{len(alive)} passed", flush=True)
            alive = [i for i in alive
                     if all(res2.get((i, s)) for s, _ in rest)]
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
