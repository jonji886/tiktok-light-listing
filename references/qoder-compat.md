# 运行环境兼容说明（Qoder 编辑器 vs WorkBuddy）

> 本 skill 原在 WorkBuddy 维护。SKILL.md 正文里的"凭证由 WorkBuddy 注入 / browser-use 禁 CDP /
> 无 execute_js 只能走 LevelDB"等表述默认指 WorkBuddy。
>
> **2026-12-04 重大更正**：初版本文曾判"Qoder 无 LinkFox MCP → 默认改 bailian"，**该结论错误**。
> LinkFox 官方 MCP 本就是标准 streamable-http 服务，可在 Qoder 直接注册连接器接通；`proxy_call` 在 Qoder
> 已实测可用（见第 2 节证据）。因此找货默认通道**两宿主都回 `linkfox`**，bailian/aibuy 降级为兜底。

## 1. 宿主判定：`scripts/host_env.py`

- 找货默认通道 **两宿主恒为 `linkfox`**（Qoder 也已注册 linkfox 连接器，见第 2 节）；
  `host_env.py` 只判定宿主用于 banner/诊断，不再据宿主改道。
- Qoder 探针（2026-12-04 实测稳定注入）：`QODER_PRODUCT_ID` / `QODER_CONFIG_DIR` / `QODER_HOME` /
  `QODER_BUSINESS_PRODUCT` / `QODER_AGENT_SDK_VERSION` / `QODERCN_CLI`。
- 优先级（高 → 低）：显式 `--channel` > `TIKTOK_SOURCING_CHANNEL`（连接器掉线/未注册时强制 `bailian`/`aibuy` 兜底）
  > 默认 `linkfox`。`TIKTOK_AGENT_HOST=qoder|workbuddy` 仅影响 banner 里的宿主名，不影响通道。
- 用法：`opportunity_to_sourcing.py` 不填 `--channel` 即默认 linkfox 并打 `[host] …` 横幅。
  手动探测：`python3 scripts/host_env.py`。
- 回归：`tests/test_host_env.py`（覆盖两宿主默认 linkfox、通道 override、宿主 override 不改通道）。
- ⚠ **前提**：通道默认 linkfox 依赖 linkfox 连接器在本环境已注册（`mcp__linkfox__proxy_call` 可见）。
  换新机器/新账号若未注册，Agent 须显式 `--channel bailian`，或先按第 2 节注册连接器。

## 2. LinkFox MCP 主通道（WorkBuddy 内置 / Qoder 可注册，均可用）

### 2.1 真实接入形态（连接器源码实证，VERIFIED 2026-12-04）

来自 WorkBuddy linkfox 连接器缓存（`~/.workbuddy/plugins/cache/.../linkfox/1.3.0-.../`）：

| 项 | 值 |
|---|---|
| MCP 工具网关 | streamable-http `https://mcp-tool-gateway.linkfox.com/mcp/any-tool`（源：连接器 `mcp.json`） |
| MCP 工具 | `proxy_call`（"Built-in proxy: all tools/call are forwarded directly"） |
| 业务路由（`proxy_call.toolName`） | `dld/productSearch`、`alibaba1688/imageSearch`、`alibaba1688/sku` 等，不加前导 `/`、保留大小写 |
| REST 网关（登录/套餐/订单，非找货） | `https://tool-gateway.linkfox.com` |
| 团队 token 服务（非找货） | `https://agent-api.linkfox.com`（早期误探此域名故全 401） |
| 鉴权头 | **`Authorization: <api_key>`**（裸串，**无 `Bearer ` 前缀**） |
| key 环境变量 | `LINKFOX_AGENT_API_KEY` 优先，回退 `LINKFOXAGENT_API_KEY`（无下划线，老客户常用） |

### 2.2 Qoder 注册步骤（已完成，2026-12-04）

通过 Qoder「连接器」以 user 作用域新增 streamable-http（配置不进 git，密钥不外泄）：

```json
{
  "mcpServers": {
    "linkfox": {
      "type": "streamable-http",
      "url": "https://mcp-tool-gateway.linkfox.com/mcp/any-tool",
      "headers": { "Authorization": "<LINKFOX key，同 .env 的 LINKFOXAGENT_API_KEY>" }
    }
  }
}
```

- 本次注册的 managed serverId：`14e02a9c-076d-48dc-b1a8-df34a8976cca`（`status: ready`）。
- key 存放在 skill `.env` 的 `LINKFOXAGENT_API_KEY=`（`.gitignore` 已排除）。
- 你手里这把 key 是 `sk-` 开头的 51 字符不透明 token（非连接器文档描述的登录流程 JWT），但 MCP 网关
  实测接受它——`dld/productSearch` 返回 `errcode:200` + 10 条真实货源。

### 2.3 端到端证据（VERIFIED 2026-12-04）

`proxy_call(toolName="dld/productSearch", arguments={keyWord:"防尘罩", cycle:"30", pageIndex:1,
pageSize:10, sortField:"orderCount30d", sortType:"desc"})` → `errcode:200`，返回含 `offerId`/
`consignPrice`(代发价)/`deliveryTime`(时效)/`salesQuantity`/`salesOrderCount`/`quantityBegin`(起批量)/
`company`/`levelName`(类目) 的真实 1688 货源。
- ⚠ `dld/productSearch` **不含发货城市**；城市仍在 `alibaba1688/imageSearch` 的 `sendGoodsAddressText` 里，
  图搜时才有（与 WorkBuddy 一致，非 Qoder 问题）。
- ⚠ 本次响应未回 `costToken`，单次扣费额度需去 LinkFox 控制台核对。数据性质仍 THIRD_PARTY_ONLY（店雷达快照）。

### 2.4 兜底与降级

- 连接器掉线/未注册/积分耗尽（HTTP 402）时：`--channel bailian`（百炼「1688智能选品」，
  `scripts/bailian_sourcing.py` 脚本直连 Streamable HTTP、不走 MCP，凭证 `.env` 的 `DASHSCOPE_API_KEY`
  已配置，¥0.058/次，带官方履约标签但无发货城市/多图）；再不可用退 `--channel aibuy`（免积分，mtop token 会过期属预期）。
- `linkfox_oauth.py` 的"MCP `alibaba1688/sku` 落盘"步骤在 Qoder 现已可用（同一连接器）；
  若走 bailian/aibuy，价格三源裁决退化为"详情页值 / `selection_intake` 价"入账并留痕，不等 MCP sku。

## 3. 凭证来源

- 正文多处"凭证由 WorkBuddy 注入"在 Qoder 不成立。Qoder 靠 `.env` + `scripts/erp_token.txt`
  （JWT，2026-12-10 到期）。
- `scripts/erp_client.py` / `scripts/batch_listing.py` 有 `_auto_load_env`，会自动读 `.env`。
- ERP 全链路接口在 Qoder 实测可用（`health_check.py` = PASS 23 / WARN 1 / FAIL 0）。

## 4. 浏览器能力差异（旧"已排除路线"需按 Qoder 重验）

- 正文基于 WorkBuddy 浏览器能力下的硬结论——「browser-use 禁 CDP/命令行浏览器」「WorkBuddy 浏览器通道
  无 execute_js，只能走本地 LevelDB 捞 JWT」——在 Qoder **不成立**：
  - Qoder 无 `mcp__browser__*` 工具（`scripts/opp_center.py` / `scripts/compass_pull.py` 里引用的该工具名
    在本环境不存在）。浏览器操作改走 `browser-use` skill（Qoder Browser Connector，Playwright 定位器 +
    持久 JS 状态）或 `node-repl`（Run JavaScript for Browser Use，**具备 execute_js + emitImage 截图**）。
  - 2026-12-04 实测：Qoder Bash 可直接读 Chrome LevelDB（`erp_token_grab.py` 不被 SIGTERM，缺 token
    只因当前无 ERP 登录态）；登录态既可 execute_js 直读 sessionStorage，也可本地 LevelDB 捞取。
  - 机会卡"抄卡"曾列的四重排除证据中，①Keychain/Cookie 被沙箱 SIGTERM ②browser-use 禁 CDP 均为
    WorkBuddy 专属，Qoder 下失效；③匿名 curl 302、④TikTok 签名头 与平台无关，仍成立。

## 5. 其余不受影响

- ERP 采集/认领/编辑/发布/验证/回流全链路接口、本地纯 Python 脚本、Swift OCR（`/usr/bin/swift` 在）、
  `pytest`（631 passed）均在 Qoder 正常。
- 系统 `python3` = 3.9.6，脚本兼容；如需 3.12 用 `~/.local/bin/python3.12`。
