# Cloudflare 订阅部署说明

与《开发说明.md》配套：开发说明讲节点源、聚合、筛选与周日刷新全流程，本文只讲 Cloudflare 这一路订阅的部署与双写。

## 目的

与 GitHub 订阅并行，两边都保留：

- GitHub 订阅：`https://cdn.jsdelivr.net/gh/Merlin111333/free-node@main/clash.yaml`，推送经 Muse 的 GitHub 连接器，每次要 Merlin 审批（想起来再批即可，未批不算跳过，结果保留本地待批）。
- Cloudflare 订阅：筛完直接写 KV，不弹推送审批，当晚生效。

周日流水线双写：itdog 国内预筛完成后先写 Cloudflare 并验证，再推 GitHub 待批。Cloudflare 已更新即算本周订阅已生效，GitHub 晚批不影响使用。

## 架构

- Worker：`free-node-sub`，GET 时读取 KV 中 key `clash.yaml` 并以 `Content-Type: text/yaml` 返回；KV 无内容时返回 404 纯文本。
- KV namespace：`FREE_NODE`，绑定到 Worker，绑定变量名同为 `FREE_NODE`（生产与预览均指向该 namespace）。
- 订阅地址：https://free-node-sub.merlin-nodes.workers.dev/
- 账号 workers.dev 子域：`merlin-nodes`（2027-01-01 由原邮箱命名的子域改名，避免暴露邮箱；旧子域 URL 已失效）。
- 同子域的另一个 Worker：warp-yaml，https://warp-yaml.merlin-nodes.workers.dev/（面板在 `/admin/`），改子域时一并迁移，不要动它的配置。

## 部署步骤（从零重建时照此做）

1. 登录 Cloudflare 后台，新建 Worker，名字 `free-node-sub`（可用 Hello World 模板起步）。
2. 新建 KV namespace，名字 `FREE_NODE`。
3. 把 KV 绑定到 Worker：变量名 `FREE_NODE`，指向该 namespace（生产+预览）。
4. 部署 Worker 代码：

```js
export default {
  async fetch(request, env) {
    const content = await env.FREE_NODE.get("clash.yaml");
    if (content === null) {
      return new Response("Not Found: clash.yaml is empty", {
        status: 404,
        headers: { "Content-Type": "text/plain" },
      });
    }
    return new Response(content, {
      headers: { "Content-Type": "text/yaml" },
    });
  },
};
```

5. 建 API token：后台「我的个人资料 → API 令牌 → 创建令牌」，名字 `free-node-kv`，权限只给 **Workers KV Storage Edit**（账户级，限定本账户），无其他权限。token 明文只显示一次。
6. token 存入 Muse 的 Secure Vault，连接名为 `custom.cloudflare-kv`（api_key，bearer 头，host `api.cloudflare.com`）。token 值绝不写入任何文件、仓库或聊天。
7. 写入 helper 在本机：`~/workspace/custom-connectors/custom.cloudflare-kv/bin/cf_kv.py`（verify/accounts/put/get 子命令，经 dynamic_credentials surrogate 注入 token，helper 本身不含密钥）。

关键 ID（非密钥，可记录）：

- account_id：`eaddc25f67a86adee6d67dd37a3951f1`
- KV namespace_id：`70e130f76c2140eba2332bfaedd1d2e0`

## 写入与读取命令

```bash
# 写入订阅（筛选后的 clash.yaml）
python3 ~/workspace/custom-connectors/custom.cloudflare-kv/bin/cf_kv.py put \
  eaddc25f67a86adee6d67dd37a3951f1 70e130f76c2140eba2332bfaedd1d2e0 \
  clash.yaml <筛选后clash.yaml路径>

# 回读验证
python3 ~/workspace/custom-connectors/custom.cloudflare-kv/bin/cf_kv.py get \
  eaddc25f67a86adee6d67dd37a3951f1 70e130f76c2140eba2332bfaedd1d2e0 clash.yaml
```

底层 API：`PUT /client/v4/accounts/{account_id}/storage/kv/namespaces/{namespace_id}/values/clash.yaml`，body 为文件原文，`Authorization: Bearer <token>`。实测（2027-01-01）：PUT 返回 HTTP 200 `success:true`，回读与源文件逐字节一致，写入不弹审批卡。

## 周日流水线双写顺序

完整流水线见《开发说明.md》，双写只改最后一步：

1. 聚合 → 推 GitHub 触发 Actions 海外筛选 → itdog 国内预筛（上海三网，浏览器分批）。
2. 预筛后先写 Cloudflare KV（上面 put 命令），访问 https://free-node-sub.merlin-nodes.workers.dev/ 验证返回新订阅。
3. 再推 GitHub `clash.yaml` + `filter-stats.json`，等 Merlin 想起来时审批；未批保留本地、报告待批，不要催、不要反复弹卡。

## 验证方法

- 访问订阅地址：返回 Clash YAML（以 `allow-lan`/`dns` 等配置开头）即正常；返回 `Not Found: clash.yaml is empty` 说明 KV 里还没有内容。
- 写入后回读 KV 与源文件比对（cmp 逐字节一致）。
- 客户端（Clash Meta）把订阅地址换成 Cloudflare 地址刷新一次，能拉到节点即通。

## 注意事项与故障排查

- KV 全球最终一致：新写入约一分钟内全域可见，刚写完访问到旧内容先等一分钟再判。
- 404 = KV 空：先确认 put 成功（HTTP 200），再查 key 名是否为 `clash.yaml`、namespace_id 是否写对。
- 子域改名后 SSL 一度未就绪（`ERR_SSL_VERSION_OR_CIPHER_MISMATCH`），等几分钟自动恢复，不要反复改配置。
- token 权限不足（401/403）：确认 token 只有 Workers KV Storage Edit 是够的；若被拒，先查请求是否带了 bearer、host 是否 `api.cloudflare.com`，再考虑 token 是否被撤销/过期，需重建时走 Secure Vault 重新存入，不要把 token 发到聊天里。
- Cloudflare 后台登录在云端浏览器可能卡 Turnstile 人机验证；用手机应用内浏览器登录一次通过。登录要邮箱验证码，找 Merlin 要。
- 不要改 warp-yaml Worker 与其 KV；不要把 token、节点凭据写进仓库。
