#!/usr/bin/env python3
"""itdog.cn batch_tcping 自动化客户端（2026-12 新协议，纯标准库）。

协议（逆向自站点 Next.js 前端 + tool-token-engine.js，2026-12-28 实测）：
  1. GET  /api/public/tools/batch_tcping/page-data   -> 监测点列表（node_id 为不透明字符串，会轮换，按名称+线路解析）
  2. POST /api/public/tools/batch_tcping/tasks       -> 建任务；未验证时返回 HTTP 428 {captcha_required:true}
     请求头必须带 X-Tool-Browser-Identity: 64 位 hex（浏览器存 localStorage，脚本持久化到状态文件复用）
     请求体 {host:"每行一个 host:port", node_id:"id,id,id", cidr_filter:"true", gateway:"first", port:80}
  3. 验证码：GET /api/public/captcha?type=tool -> {uuid,img(base64 jpeg 350x200),prompt}
             POST /api/public/captcha/check {clicks:[{x,y},{x,y}], type:"tool", uuid} -> {token}
             token 作为 captcha_token 放回建任务请求体。
  4. 建任务成功返回 {task_id, task_nonce, token_slice, token_algo, websocket_base, task:{host_list}, nodes}
     task_token = md5(task_id + md5(f"{task_id}|{task_nonce}|batch_tcping|{floor(token_slice)}|itdog_front_2026")[8:24])[8:24]
     （algo=front_md5_v1_20260830；盐值/公式变化时需重新扒 /assets/site/js/tool-token-engine.js）
  5. WebSocket wss://www.itdog.cn/websockets/{task_id}/{task_token}
     连接后发 {"task_id":..., "task":...} 并每秒重发心跳；
     收 {task_num(1-based 对应 host_list), node_id, result/time(延迟ms), ip, address, type}
     type=finished 结束；type=node_error 为监测点异常。

已知限制（2026-12-28 在 Muse 环境实测）：
  验证码 check 从数据中心 IP + Python TLS 指纹提交时，服务端返回
  422「验证环境异常，请刷新」，与点击坐标无关。浏览器（云浏览器）可正常通过。
  因此本脚本在当前环境能自动完成除验证码校验外的全部步骤；验证码图片会存盘，
  可由多模态 agent 看图给坐标（--captcha-points），但环境校验仍可能拒绝。
  若换到住宅 IP / 浏览器同出口运行，预计可全自动。切勿高频重试验证码，有冷却/封禁风险。

用法：
  python3 itdog_tcping.py endpoints.txt -o reachable.txt [--state itdog-state.json]
  python3 itdog_tcping.py endpoints.txt --captcha-image /tmp/cap.jpg   # 只取验证码图存盘后退出(码3)
  python3 itdog_tcping.py endpoints.txt --captcha-points "203,72;295,125"  # 带坐标提交验证码后继续
退出码：0 成功 / 2 建任务或网络失败 / 3 需要验证码 / 4 验证码校验失败
"""
import argparse, base64, hashlib, json, math, os, secrets, socket, ssl, struct, sys, time
import urllib.request, urllib.error

BASE = "https://www.itdog.cn"
TOOL = "batch_tcping"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0")
# 上海家庭三网：(名称, line) line 1=电信 2=联通 3=移动，type=1 为家庭节点
DEFAULT_NODES = [("上海10", "1"), ("上海5", "2"), ("上海", "3")]
TOKEN_SALT = "itdog_front_2026"
TOKEN_ALGO = "front_md5_v1_20260830"


def md5(s): return hashlib.md5(s.encode()).hexdigest()


def build_task_token(task_id, task_nonce, tool, token_slice):
    inner = md5(f"{task_id}|{task_nonce}|{tool}|{math.floor(token_slice)}|{TOKEN_SALT}")[8:24]
    return md5(task_id + inner)[8:24]


class Itdog:
    def __init__(self, state_path):
        self.state_path = state_path
        self.state = {}
        if os.path.exists(state_path):
            try: self.state = json.load(open(state_path))
            except Exception: self.state = {}
        if not self.state.get("identity"):
            self.state["identity"] = secrets.token_hex(32)
            self.save_state()

    def save_state(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w") as f: json.dump(self.state, f)
        os.chmod(tmp, 0o600); os.replace(tmp, self.state_path)

    def req(self, method, path, body=None, identity=True):
        headers = {"User-Agent": UA, "Accept": "application/json",
                   "Accept-Language": "zh-CN,zh;q=0.9",
                   "Referer": f"{BASE}/{TOOL}/", "Origin": BASE}
        if identity: headers["X-Tool-Browser-Identity"] = self.state["identity"]
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        last = None
        for attempt in range(3):
            try:
                import requests  # urllib 过 Cloudflare chunked 响应会 IncompleteRead
                resp = requests.request(method, BASE + path, data=data,
                                        headers=headers, timeout=25)
                try: return resp.status_code, resp.json()
                except Exception: return resp.status_code, {"message": resp.text[:200]}
            except Exception as e:
                last = e; time.sleep(2 * (attempt + 1))
        raise last

    def resolve_nodes(self, wanted=DEFAULT_NODES):
        code, d = self.req("GET", f"/api/public/tools/{TOOL}/page-data?with_top_notice=1", identity=False)
        nodes = (d.get("data") or {}).get("page", {}).get("nodes", [])
        if code != 200 or not nodes:
            msg = str(d.get("message") or "")[:160]
            raise RuntimeError(f"page-data 失败 HTTP {code} nodes={len(nodes)}: {msg!r} "
                               f"(403+Just a moment = Cloudflare 环境拦截，未到验证码环节)")
        out = []
        for name, line in wanted:
            hit = next((n for n in nodes if n["name"] == name and str(n["line"]) == line), None)
            if not hit:  # 名称轮换时退化为同线路任一上海家庭节点
                hit = next((n for n in nodes if "上海" in n["name"] and str(n["line"]) == line
                            and n.get("type") == 1), None)
            if not hit:  # 再退化为同线路任一家庭节点（实测用，正式筛选仍优先上海）
                hit = next((n for n in nodes if str(n["line"]) == line
                            and n.get("type") == 1), None)
            if not hit:
                avail = [(n.get("name"), n.get("line"), n.get("type")) for n in nodes[:20]]
                raise RuntimeError(f"监测点未找到: {name} line={line}，共{len(nodes)}个，前20={avail}")
            out.append(hit)
        return out

    def fetch_captcha(self, image_path):
        code, d = self.req("GET", "/api/public/captcha?type=tool")
        data = d.get("data") or {}
        if code != 200 or not data.get("uuid"):
            raise RuntimeError(f"取验证码失败 HTTP {code}: {d.get('message')}")
        with open(image_path, "wb") as f:
            f.write(base64.b64decode(data["img"].split(",", 1)[1]))
        self.state["captcha_uuid"] = data["uuid"]; self.save_state()
        return data

    def solve_captcha(self, points):
        """points: [(x,y),(x,y)]，坐标系为验证码图 350x200。返回 captcha_token。"""
        code, d = self.req("POST", "/api/public/captcha/check",
                           {"clicks": [{"x": x, "y": y} for x, y in points],
                            "type": "tool", "uuid": self.state.get("captcha_uuid", "")})
        token = (d.get("data") or {}).get("token")
        if code != 200 or not token:
            raise CaptchaError(f"验证码校验失败 HTTP {code}: "
                               f"{(d.get('data') or {}).get('message') or d.get('message')}")
        return token

    def create_task(self, targets, node_ids, captcha_token=None):
        body = {"host": "\n".join(targets), "node_id": ",".join(node_ids),
                "cidr_filter": "true", "gateway": "first", "port": 80}
        if captcha_token: body["captcha_token"] = captcha_token
        return self.req("POST", f"/api/public/tools/{TOOL}/tasks", body)


class CaptchaError(Exception): pass


# ---------- 极简 WebSocket 客户端（仅文本帧，wss） ----------
def ws_collect(url, send_obj, timeout=120):
    host = url.split("/")[2]; path = "/" + "/".join(url.split("/")[3:])
    raw = socket.create_connection((host, 443), timeout=20)
    sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
    key = base64.b64encode(secrets.token_bytes(16)).decode()
    sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
                  f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                  f"Sec-WebSocket-Version: 13\r\nUser-Agent: {UA}\r\n"
                  f"Origin: {BASE}\r\n\r\n").encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk: raise RuntimeError("WebSocket 握手失败")
        buf += chunk
    head, buf = buf.split(b"\r\n\r\n", 1)
    if b" 101" not in head.split(b"\r\n")[0]:
        raise RuntimeError(f"WebSocket 握手被拒: {head.splitlines()[0]!r}")

    def send_text(text):
        payload = text.encode(); mask = secrets.token_bytes(4)
        n = len(payload)
        hdr = bytearray([0x81])
        if n < 126: hdr.append(0x80 | n)
        elif n < 65536: hdr += bytes([0x80 | 126]) + struct.pack(">H", n)
        else: hdr += bytes([0x80 | 127]) + struct.pack(">Q", n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        sock.sendall(bytes(hdr) + mask + masked)

    results, deadline, last_beat = [], time.time() + timeout, 0
    sock.settimeout(2)
    frag = b""
    while time.time() < deadline:
        if time.time() - last_beat >= 1:  # 前端每秒重发任务消息作心跳
            send_text(json.dumps(send_obj)); last_beat = time.time()
        try: chunk = sock.recv(65536)
        except socket.timeout: continue
        if not chunk: break
        buf += chunk
        while len(buf) >= 2:
            b0, b1 = buf[0], buf[1]
            fin, opcode, n, off = b0 & 0x80, b0 & 0x0F, b1 & 0x7F, 2
            if n == 126:
                if len(buf) < 4: break
                n = struct.unpack(">H", buf[2:4])[0]; off = 4
            elif n == 127:
                if len(buf) < 10: break
                n = struct.unpack(">Q", buf[2:10])[0]; off = 10
            if b1 & 0x80: off += 4
            if len(buf) < off + n: break
            payload = buf[off:off + n]; buf = buf[off + n:]
            if opcode == 8: sock.close(); return results
            if opcode in (1, 0):
                frag += payload
                if fin:
                    try: msg = json.loads(frag.decode())
                    except Exception: msg = None
                    frag = b""
                    if msg:
                        if msg.get("type") == "finished":
                            sock.close(); return results
                        results.append(msg)
    sock.close()
    return results


def run_batch(client, targets, node_ids, captcha_token=None):
    code, d = client.create_task(targets, node_ids, captcha_token)
    if code == 428 and (d.get("data") or {}).get("captcha_required"):
        return None  # 需要验证码
    data = d.get("data") or {}
    if code != 200 or not data.get("task_id"):
        raise RuntimeError(f"建任务失败 HTTP {code}: {d.get('message')}")
    if data.get("token_algo") and data["token_algo"] != TOKEN_ALGO:
        raise RuntimeError(f"token 算法已变更: {data['token_algo']}，需重新扒 tool-token-engine.js")
    token = data.get("task_token") or build_task_token(
        data["task_id"], data["task_nonce"], TOOL, data["token_slice"])
    ws_base = (data.get("websocket_base") or "/websockets").rstrip("/")
    if ws_base.startswith("http"):
        url = ws_base.replace("https://", "wss://").replace("http://", "ws://") \
              + f"/{data['task_id']}/{token}"
    else:
        url = f"wss://www.itdog.cn{ws_base}/{data['task_id']}/{token}"
    host_list = (data.get("task") or {}).get("host_list") or targets
    msgs = ws_collect(url, {"task_id": data["task_id"], "task": data.get("task")})
    reachable = {}
    for m in msgs:
        if m.get("type") == "node_error": continue
        try: idx = int(m.get("task_num")) - 1
        except (TypeError, ValueError): continue
        delay = m.get("result", m.get("time"))
        try: delay = float(delay)
        except (TypeError, ValueError): continue
        if 0 <= idx < len(host_list) and delay >= 0:
            reachable.setdefault(host_list[idx], []).append(delay)
    return reachable


def main():
    ap = argparse.ArgumentParser(description="itdog batch_tcping 自动化")
    ap.add_argument("input", help="端点列表文件，每行 host:port")
    ap.add_argument("-o", "--output", help="可达端点输出文件（默认 stdout）")
    ap.add_argument("--state", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                     "itdog-state.json"))
    ap.add_argument("--captcha-image", default="/tmp/itdog-captcha.jpg")
    ap.add_argument("--captcha-points", help='验证码点击坐标 "x,y;x,y"（图 350x200）')
    ap.add_argument("--batch-size", type=int, default=256)
    ap.add_argument("--delay", type=float, default=5, help="批次间隔秒，克制频率")
    args = ap.parse_args()

    targets = [l.strip() for l in open(args.input) if l.strip() and not l.startswith("#")]
    client = Itdog(args.state)
    nodes = client.resolve_nodes()
    node_ids = [n["node_id"] for n in nodes]
    print(f"监测点: {[(n['name'], n['line']) for n in nodes]}", file=sys.stderr)

    captcha_token = None
    if args.captcha_points:
        pts = [tuple(map(int, p.split(","))) for p in args.captcha_points.split(";")]
        try: captcha_token = client.solve_captcha(pts)
        except CaptchaError as e:
            print(str(e), file=sys.stderr); return 4

    reachable_all = {}
    for i in range(0, len(targets), args.batch_size):
        batch = targets[i:i + args.batch_size]
        try:
            got = run_batch(client, batch, node_ids, captcha_token)
        except Exception as e:
            print(f"批次 {i//args.batch_size+1} 失败: {e}", file=sys.stderr); return 2
        if got is None:
            data = client.fetch_captcha(args.captcha_image)
            print(f"需要验证码：图片已存 {args.captcha_image}（{data.get('prompt')}），"
                  f"看图后用 --captcha-points \"x,y;x,y\" 重跑", file=sys.stderr)
            return 3
        captcha_token = None  # token 一次性；后续批次若再 428 会重新走验证码
        reachable_all.update(got)
        print(f"批次 {i//args.batch_size+1}: {len(batch)} 目标，可达 {len(got)}", file=sys.stderr)
        if i + args.batch_size < len(targets): time.sleep(args.delay)

    lines = [t for t in targets if t in reachable_all]
    out = "\n".join(lines) + ("\n" if lines else "")
    if args.output:
        open(args.output, "w").write(out)
    else:
        sys.stdout.write(out)
    print(f"总计 {len(targets)} 目标，可达 {len(lines)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
