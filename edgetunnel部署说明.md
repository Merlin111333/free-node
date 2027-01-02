# edgetunnel 部署说明

2027-01-02 实际部署记录。edgetunnel（CMliu）部署在 Cloudflare Pages，绑自定义域名，生成 VLESS 节点订阅；再把优选 IP 用 itdog 上海三网筛选，固定三网全通的 IP，最后按 free-node 格式生成 Clash 配置。

## 架构

- 域名：merlinnode.ccwu.cc（DNSHE 免费域名，ccwu.cc 后缀可托管 Cloudflare，有效期 10 年）
- DNS：Cloudflare 托管（NS keenan.ns.cloudflare.com / lorna.ns.cloudflare.com）
- 节点服务：Cloudflare Pages 项目 edgetunnel（edgetunnel-2ea.pages.dev），自定义域名 node.merlinnode.ccwu.cc
- 存储：KV 命名空间 edgetunnel-kv，绑定名 KV
- 管理后台：https://node.merlinnode.ccwu.cc/admin ，密码为环境变量 ADMIN（不在本文记录）

## 部署步骤

### 1. 注册免费域名

1. 打开 https://my.dnshe.com 注册。注意：
   - muse.ai 等小众邮箱会被拒，只支持谷歌/微软/腾讯/网易/苹果/雅虎/新浪/搜狐/EDU 等公共邮箱
   - Cloudflare Turnstile 真人验证会拦机房 IP 和自动化浏览器，需在自己手机/电脑浏览器注册
   - 域名前缀不支持连字符（表单提示支持但实际拒绝）
2. 申请免费域名，后缀选 ccwu.cc（可托管 Cloudflare；us.ci、cc.cd、de5.net 也可以）
3. 域名管理页先不要改 NS

### 2. 托管到 Cloudflare

1. Cloudflare 控制台 Add a site，填域名，选免费计划
2. 记下分配的两条 NS
3. 回 DNSHE 域名管理页，把 NS 改为 Cloudflare 的两条，保存
4. 等 NS 生效（dig NS 域名 能看到 cloudflare 即生效，通常几分钟）

### 3. 部署 edgetunnel 到 Pages

1. 下载 https://github.com/cmliu/edgetunnel 的 main 分支 zip，取出 `_worker.js` 单独打成 zip
2. Cloudflare 控制台 Workers & Pages → Create → Pages → Upload assets，项目名 edgetunnel，上传 zip 部署
3. 项目 Settings：
   - 环境变量添加 `ADMIN` = 管理员密码
   - 绑定 KV 命名空间：新建 edgetunnel-kv，绑定名必须为 `KV`
4. 重新上传一次 zip 重新部署，使变量和绑定生效
5. Custom domains 绑定 node.域名，确认添加 CNAME 记录（已代理）
6. 访问 https://node.域名/admin 登录后台，订阅链接在后台查看：
   - Clash：`/sub?token=<token>&clash`
   - 自适应：`/sub?token=<token>`

注意：国内网络可能连不上新域名下载订阅，先开着别的节点导入，同步成功后节点走优选 IP 不依赖域名。

### 4. 优选 IP 筛选（itdog 三网）

后台优选模式对比（实测）：
- 优选订阅生成器（sub.cmliussss.net）：下发的 IP 质量差，多数连不上，不要用
- 随机优选：CF 官方优选池随机抽，数量 1~99，每次更新订阅换一批
- 指定优选/自定义优选：一行一个 IP:端口，固定不变

筛选流程：
1. 后台改随机优选，数量 99，指定端口 443，保存
2. 拉 Clash 订阅，提取 99 个 server IP
3. itdog.cn 批量 TCPing，监测点选上海电信家庭、上海联通家庭、上海移动家庭，目标粘贴 IP:443
4. 统计三网全部有响应的 IP（2027-01-02 实测 99 个中 89 个三网全通，3 个三网全不通，7 个单网超时；最快移动 37ms、电信 45ms）
5. 后台改指定优选，填入三网全通的 IP:443，保存

固定 IP 时间久了可能变差，隔段时间重跑一轮筛选换一批。

其他设置：
- ECH：开启（EchConfig DNS 用 https://dns.alidns.com/dns-query）
- ProxyIP：自动获取即可；手动指定地区（如香港）实测不如自动

### 5. 生成 free-node 格式 Clash 配置

edgetunnel 自带订阅的分组不符合习惯，用脚本重组：
- 节点命名 ☁️ CF优选-1..N
- 分组：🚀 选择代理（自动选择/手动选择/延迟最低/DIRECT/全部节点）、♻️ 自动选择（url-test，tolerance 50）、⚡ 延迟最低（url-test，tolerance 0）、👆 手动选择、⛔ 广告拦截、🐟 漏网之鱼
- 规则：小红书直连、GEOSITE cn 直连、GEOIP CN 直连、广告拦截、MATCH 漏网之鱼
- DNS/sniffer 与 free-node 配置一致
- 发布前必须用 mihomo 内核验证：`mihomo -t -f 配置.yaml`

成品：本仓库 `edgetunnel.yaml`，订阅地址 https://cdn.jsdelivr.net/gh/Merlin111333/free-node@main/edgetunnel.yaml
同时存了一份到 Cloudflare KV（FREE_NODE 命名空间的 edgetunnel.yaml 键）作备份。

地区分组不做：优选 IP 出口地区由 ProxyIP 决定，不分国家。

## 维护

- 更新优选：重跑第 4 步筛选 → 后台改指定优选 → 重新生成配置 → mihomo 验证 → 推送本仓库（GitHub 写入需人工批准）→ jsDelivr 缓存必要时 purge
- edgetunnel 本体更新：重新下载 _worker.js 打 zip 上传 Pages 重新部署，变量和 KV 绑定保留
- 域名续期：ccwu.cc 到期前 180 天可在 DNSHE 免费续
