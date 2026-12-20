# Cyberboss 教程（把 wxrpa-bridge 接成一套能聊天的微信 AI）

## 0. 先说清楚分工

一套能用的系统里有两个部分：

| 组件 | 角色 | 干什么 |
|---|---|---|
| **wxrpa-bridge**（本仓库） | 手 | 操作微信窗口：读消息、打字发消息、收图识图、发文件/表情/语音 |
| **Cyberboss**（<https://github.com/WenXiaoWendy/cyberboss>） | 大脑与调度 | 把微信消息交给本地 coding runtime（Claude Code / Codex）跑，并负责：**消息闸门**（防止重复/并发跑飞）、**定时提醒**、**授权审批**（/yes /always）、**文件与表情发送**、**线程管理**、**本地日记/时间线**、**随机唤醒**等 |

wxrpa-bridge 对外暴露的是一套 **iLink 兼容 HTTP 端点**（`http://127.0.0.1:49330`），Cyberboss 的 weixin 适配器原本连的是微信官方 iLink 服务；把它的 `baseUrl` 指向本地桥，Cyberboss 就以为自己在跟官方服务聊天，整套逻辑照常运转。

```
微信（小号，屏幕上的窗口）
   ▲  UIA 读窗口 / 模拟输入
   │
wxrpa-bridge :49330  ◄── iLink HTTP ──►  Cyberboss（node 进程）
                                            │
                                            ├─ Runtime：Claude Code / Codex
                                            └─ 状态：~/.cyberboss（账号、会话、提醒、日记…）
```

---

## 1. 准备环境

- **Node.js >= 22**（`node -v` 确认）
- 本机已装好 **Claude Code**（`claude` 命令）或 **Codex**（`codex` 命令）之一，且能正常启动对话
- Windows 上如果会用到截图功能，需要本机有 Chrome / Edge
- 先把 **wxrpa-bridge 跑通**（见 [docs/SETUP.md](SETUP.md)）

## 2. 安装 Cyberboss

```powershell
git clone https://github.com/WenXiaoWendy/cyberboss.git
cd cyberboss
npm install
```

## 3. 配置环境变量

Cyberboss 按这个顺序读变量：当前目录 `.env` → `%USERPROFILE%\.cyberboss\.env` → 当前 shell。建议写到 `C:\Users\<你>\.cyberboss\.env`：

```dotenv
CYBERBOSS_USER_NAME=你的名字
CYBERBOSS_USER_GENDER=female
CYBERBOSS_ALLOWED_USER_IDS=你的微信 user id
CYBERBOSS_WORKSPACE_ROOT=D:\你的项目目录
CYBERBOSS_RUNTIME=claudecode
```

说明：

| 变量 | 含义 |
|---|---|
| `CYBERBOSS_USER_NAME` / `CYBERBOSS_USER_GENDER` | 用来生成人格模板 `~/.cyberboss/weixin-instructions.md`，第一次跑之前先设好 |
| `CYBERBOSS_ALLOWED_USER_IDS` | 只允许这些 user id 跟它对话（多个用逗号隔开）。**用 wxrpa-bridge 时填 `wxrpa_bridge.py` 里的 `SENDER_ID`** |
| `CYBERBOSS_WORKSPACE_ROOT` | 默认工作目录（`/bind` 之前的兜底） |
| `CYBERBOSS_RUNTIME` | `claudecode` 或 `codex` |
| `CYBERBOSS_CLAUDE_COMMAND` / `CYBERBOSS_CLAUDE_MODEL` / `CYBERBOSS_CLAUDE_PERMISSION_MODE` | 可选：Claude 的启动命令 / 模型 / 权限模式 |
| `CYBERBOSS_VISION_*` | 可选：让文本模型也能识图的 OpenAI 兼容识图 API（用 wxrpa 收到图片时也可以走 wxrpa 的识图） |

其他可选项（`CYBERBOSS_CODEX_*`、`CYBERBOSS_WEIXIN_*`、行踪服务 `CYBERBOSS_LOCATION_*`）见 Cyberboss 仓库 README.zh-CN.md。

## 4. 手动创建微信账号配置（不用扫码）

用 wxrpa-bridge 时**不需要** `npm run login`（那是连官方 iLink 服务时扫码用的）。直接手写一个账号文件就行。

在 `%USERPROFILE%\.cyberboss\accounts\` 下新建一个 `<accountId>.json`，例如 `wxrpa-local.json`：

```json
{
  "accountId": "wxrpa-local",
  "rawAccountId": "wxrpa-local",
  "token": "local-wxrpa",
  "baseUrl": "http://127.0.0.1:49330",
  "userId": "",
  "savedAt": "2026-12-20T00:00:00.000Z"
}
```

要点：

- **文件名（去掉 `.json`）就是 `accountId`**，两个保持一致
- **`token` 必须是非空字符串**（Cyberboss 启动时会检查），但 wxrpa-bridge 并不校验它，随便填什么都行
- **`baseUrl` 指向本地桥** `http://127.0.0.1:49330`
- `userId` 留空即可
- `.env` 里的 `CYBERBOSS_ALLOWED_USER_IDS` 设成和 `wxrpa_bridge.py` 里 `SENDER_ID` 一样的值（例如 `my-wechat-user-001`）
- 如果 `accounts/` 里同时有多个账号文件，在 `.env` 里加一行 `CYBERBOSS_ACCOUNT_ID=wxrpa-local` 指定用哪个

可以用 `npm run accounts` 确认账号读到了。

> 以后如果想改连官方 iLink 服务，再跑 `npm run login` 扫码生成官方账号即可，两者不冲突。

## 5. 启动

```powershell
cd cyberboss
npm run shared:start
```

`shared:start` 是默认启动方式：起共享 runtime bridge + 共享微信桥接，一直挂着别关（不要丢后台）。

想在本机终端里同步看同一条会话，另开一个终端：

```powershell
npm run shared:open
```

诊断：

```powershell
npm run shared:status   # 看 runtime 进程、共享桥接、readyz 状态
npm run doctor          # 看当前配置、channel/runtime 边界和线程状态
```

## 6. 在微信里使用

给微信小号发消息（小号那边由 wxrpa-bridge 接住），或者直接在 Cyberboss 的终端会话里发指令：

| 命令 | 作用 |
|---|---|
| `/bind /绝对路径` | 把当前聊天绑定到某个项目目录（第一次用先绑） |
| `/status` | 看当前绑定项目、线程、模型和上下文状态 |
| `/new` | 切到新线程草稿（并生成换窗交接） |
| `/switch <threadId>` | 切到指定线程 |
| `/stop` | 停止当前线程里的运行 |
| `/yes` / `/always` / `/no` | 工具需要审批时：允许一次 / 当前项目持续允许 / 拒绝 |
| `/model` / `/model <id>` | 看 / 切模型 |
| `/checkin <min>-<max>` | 调整随机唤醒区间（分钟） |
| `/reread` | 重新读取最新人格/操作模板 |
| `/chunk <number>` | 微信短回复的最小合并字符数 |
| `/help` | 微信内命令帮助 |

日常：普通文本消息会直接发给当前绑定的线程，回复自动从微信回来。

## 7. 常见问题

**Q：发了微信消息没反应，日志里 `inbound blocked gate=true`？**
A：这是 Cyberboss 的**消息闸门**——上一轮对话还没结束（runtime 在忙/挂起），新消息被挡住。等上一条跑完通常会放开；如果卡死超过两分钟（桌面空闲时），较新的版本会自动释放并记一条 `stale turn gate released`。

**Q：工具调用弹「🔐 【Approval】」框，回复 `/yes` 没反应？**
A：确认你回的是 `/yes`、`/always` 或 `/no` 原文，且桥没有把重复指令吞掉（wxrpa-bridge 已修复此问题）。`/always` 会把同类命令前缀加入当前工作区白名单。

**Q：`npm run shared:status` 里 readyz 不 ready？**
A：先确认 wxrpa-bridge 在跑（`curl http://127.0.0.1:49330/` 应返回 `"ok": true` 且 `attached: true`），再确认账号 json 的 `baseUrl` 指向了 49330。

**Q：换了电脑/换了微信小号要重来吗？**
A：wxrpa 桥这边改 `FRIEND` / `SELF_NAME` / `SENDER_ID` 并重新登录小号即可；cyberboss 那边 json 里 `baseUrl` 不动，`ALLOWED_USER_IDS` 跟着 `SENDER_ID` 改。

**Q：还想要 Dwell 前端、换窗、每日情书这些扩展？**
A：这些是社区/作者的定制增强，不在上游 Cyberboss 里。上游仓库只有上面这些标准能力。
