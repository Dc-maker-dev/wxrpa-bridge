# wxrpa-bridge

把 Windows 微信（4.1.15.56，UIA 可读）的**独立聊天窗口**包装成一个 **iLink 兼容 HTTP 端点**（默认 `127.0.0.1:49330`），供 [cyberboss](https://github.com/WenXiaoWendy/cyberboss) 的 weixin 适配器接入；并附带收图（.dat 解密 → 识图）、收表情包、收文件、发文件、发语音条，以及看门狗自愈。

> 想从零把自己的微信小号接进来？看下面这几篇教程（建议按顺序读）：
>
> - **[docs/SETUP.md](docs/SETUP.md)** — 安装微信 4.1.15 + 开讲述人 + 改配置 + 跑桥 + 验证（从零到第一条消息）
> - **[docs/CYBERBOSS.md](docs/CYBERBOSS.md)** — 装 Cyberboss、配 `.env`、把 `baseUrl` 指到本桥、启动与微信内命令
> - **[docs/VOICE.md](docs/VOICE.md)** — 语音条：Fish TTS + VB-Cable 虚拟声卡回环 + 发语音脚本（`voice/`）
> - **[docs/MOMENTS.md](docs/MOMENTS.md)** — 朋友圈：读/发/赞/评/回复（`wxrpa_moments.py`）

## 架构

```
cyberboss (weixin adapter, baseUrl=http://127.0.0.1:49330)
        │  iLink HTTP: /ilink/bot/getupdates (长轮询) · /ilink/bot/sendmessage
        ▼
wxrpa_bridge.py  ── UIA (pywinauto) ──►  微信独立聊天窗口（屏幕外停靠）
        │
        └─ wxrpa_media.py ─ 新图片 → .dat 解密 / wxgf 明文 temp → ffmpeg 第一帧 → 识图脚本
```

## 文件

| 文件 | 作用 |
|---|---|
| `wxrpa_bridge.py` | 主桥。读：每 ~0.6s 读聊天列表整列快照，与上一张快照按内容对齐（**不能用 runtime_id 去重**，值域窄会撞号 → 漏消息）。发：`set_text` + `Alt+S`，验证后重试 3 次。窗口停靠屏幕外（`park_window`）。 |
| `wxrpa_media.py` | 收到图片/表情包后的解密与识图：`.dat`（V2 = AES-128-ECB + 尾段单字节 XOR；解出 `wxgf` 则抽 HEVC 流 → ffmpeg 第一帧）；表情缓存是 AES-128-CBC（key=IV，seed 从 Weixin.exe 内存扫，缓存到 `emoticon_key.txt`）。AES key 从 Weixin.exe 进程内存扫，缓存到 `image_aes_key.txt`（重登会变，失效自动重扫）。 |
| `describe_image.py` | 识图脚本（OpenAI 兼容视觉接口，默认 DeepSeek）：图片 → 中文描述 / OCR。环境变量 `DEEPSEEK_API_KEY`、`DEEPSEEK_BASE_URL`、`DEEPSEEK_VISION_MODEL`；`wxrpa_media.py` 默认调用同目录这份，也可用 `WXRPA_DESCRIBE_SCRIPT` 换别的。 |
| `wxrpa_watchdog.py` | 看门狗：`heartbeat.txt` 心跳（>75s 不更新 → 重启桥）+ 端口检查 + 每 60s 用独立新进程抽查聊天窗口最后一条与桥内 `last_text` 是否一致（连续 2 次不一致 → 重启桥）。桥重启后靠 `last_text.txt` 把断档期间的消息补回来。 |
| `wxrpa_image.py` | `/dwell/send-image`：把外部发来的 data-url 图片贴进微信输入框（剪贴板 + Ctrl+V + Alt+S）发出去。 |
| `wxrpa_moments.py` | 微信朋友圈：`list` / `post` / `like` / `comment` / `reply` / `shot`。详细教程见 [docs/MOMENTS.md](docs/MOMENTS.md)。 |
| `voice/` | 发语音条示例脚本（`wx_voice_send.py` + `fish_tts.py` + `requirements-voice.txt`）。详细教程见 [docs/VOICE.md](docs/VOICE.md)。 |
| `click_open_image.py` / `try_open_image.py` / `pwshot.py` | 调试小工具（点开图片气泡 / UIA Invoke / 截屏）。 |

## 依赖

- Windows 微信 **4.1.15.56**（4.1+ 需要系统「讲述人 Narrator」`RunningState=1`，且先开讲述人再启微信；**4.2 的 UIA 树不可见，别升 4.2**；4.1.8 会被微信提示「版本过低」强制升级）
- Python 3.11+ 虚拟环境：`pip install -r requirements.txt`
- `ffmpeg` 在 PATH 里
- 可选：外部识图脚本（如 `describe_image.py`，自己另放；在 `wxrpa_media.py` 顶部 `DESCRIBE_SCRIPT` 改路径）

## 运行

```powershell
# 直接跑桥（或交给看门狗带起）
.\.venv\Scripts\python.exe -u wxrpa_bridge.py
# 推荐：看门狗会托管桥（挂了/卡了自动拉起）
.\.venv\Scripts\python.exe -u wxrpa_watchdog.py
```

开机自启：计划任务 `schtasks /Create /TN wxrpa-watchdog /SC ONLOGON /TR "powershell -WindowStyle Hidden -Command \"& 'D:\path\to\wxrpa-bridge\.venv\Scripts\python.exe' -u 'D:\path\to\wxrpa-bridge\wxrpa_watchdog.py'\""`（路径换成你的）。

## 配置点（都在文件顶部）

| 位置 | 常量 | 说明 |
|---|---|---|
| `wxrpa_bridge.py` | `FRIEND` | 独立聊天窗的标题，即对方的微信备注/昵称（比如 `Lucia`） |
| `wxrpa_bridge.py` | `SELF_NAME` | 自己（小号）的昵称 |
| `wxrpa_bridge.py` | `SENDER_ID` | iLink 侧代表这条会话的发送者 ID，自己起一个字符串就行，和 cyberboss 侧 `userId` 对上 |
| `wxrpa_bridge.py` | `PORT` | 桥监听端口，默认 49330 |
| `wxrpa_media.py` | `WECHAT_ROOT` | 微信文件根目录（如 `D:\微信\xwechat_files`） |
| `wxrpa_media.py` | 环境变量 `WXRPA_DESCRIBE_SCRIPT` | 可选：覆盖识图脚本路径（默认用同目录 `describe_image.py`） |
| `wxrpa_image.py` | 环境变量 `WXRPA_RELAY_ENV` | 可选：指向一个含 `RELAY_SECRET=...` 的 .env 文件，用于 `/dwell/send-image` 发图鉴权；不设则不鉴权（仅 127.0.0.1） |
| cyberboss 侧 | `~/.cyberboss/accounts/<account>.json` 的 `baseUrl` | 指向 `http://127.0.0.1:49330` |

## 踩过的坑

- **UIA 对象不能跨线程**：所有 UI 操作都放在同一个 worker 线程（`comtypes.CoInitialize`）。
- **`runtime_id` 会撞号**：用「整列 (class, text) 快照的后缀-前缀重叠」做去重；`seen_ids` 只留给发图确认。
- **窗口别最小化**：最小化读不到列表；停靠到屏幕外（-4000）时 UIA 仍可读。
- **连发太快会被吞**：`MIN_SEND_GAP = 0.8s`，发送后到列表里验证，失败重试。
- **日志编码**：stdout 需 `utf-8`，否则含 emoji 的消息会把 worker 线程弄崩。
- **重启后消息补回**：`last_text.txt` 记录最后看到的文本；`own_sent.json` 记住自己刚发的话，避免把自说自话当成对方发来的。
- **4.1.15 换行拆条**：带 `\n` 的长消息在 4.1.15 里是「每行一个 ChatTextItemView」——整段 `text` 匹配不上（verify 永远失败 → 重试 3 次 = 重发；`own_sent` 整段也不匹配 → 自己的话被当对方消息再入队 → 重复回复）。`do_send` 按行验证，成功后立刻 `prev_snapshot = take_snapshot()` 刷 baseline。
- **4.1.15 列表是虚拟化的**：只返回视口内的 item，一条超长消息会占满窗口、把旧消息挤出 UIA children → 快照对齐失败。`read_new` 对齐失败时会兜底看最后一条文本（不是 `last_text`、不是自己发的才当新消息），不再整列丢弃。
- **表情包占位**：4.1.15 的表情包先以无标签「动画表情」出现、随后才变成「动画表情 [标签]」；占位版压着等带标签版本（3s 超时兜底），避免同一个表情投递两次。
- **`/yes`、`/always` 这类重复指令不能被去重吞掉**：去重只用于对齐失败时的兜底，不能用在正常消息路径。

## 媒体消息

- **收到图片**（`ChatBubbleReferItemView` 文本「图片」）：`wxrpa_media` 找对应 `.dat`（V2：AES-128-ECB + XOR；解出 `wxgf` 时抽 HEVC 用 ffmpeg 取第一帧）或微信 `ImageTemp` 明文 wxgf 临时文件 → 识图脚本 → 文本描述入队。
- **收到表情包**（文本「动画表情 [标签]」）：`cache/*/Emoticon/*/*` 是 AES-128-CBC（key=IV），key = md5(f"{seed}{wxid}EMOTICON") hex 前 16B（seed 从 Weixin.exe 内存扫，缓存到 `emoticon_key.txt`）→ 解出 png/gif/wxgf → 识图。
- **收到文件**（`ChatBubbleItemView` 文本「文件\n名字[\n状态]」）：状态会反复变（对方上传中/未下载/下载中）——过滤中间态，只在就绪时入队一次；文件落盘在 `msg/file/<YYYY-MM>/<名字>`。
- **发文件给对方**：模拟 iLink 上传链：`getuploadurl` 返回本地 `/dwell/upload?filekey=…` → 收 AES-ECB 密文解密存 outbox → `sendmessage` type 4 `file_item` → worker 剪贴板 CF_HDROP + Ctrl+V + Alt+S 发出并验证。

## 语音条（发出）

全文见 **[docs/VOICE.md](docs/VOICE.md)**（VB-Cable 安装、Fish TTS 配置、脚本用法与踩坑）。要点：

- 微信 4.1.9+ 才有「发语音」；4.1.15.56 是**点一下「发语音」开始录**（不是按住），录完界面出现「发送语音」按钮，点它才发。
- 声音走 **VB-Cable 虚拟声卡回环**：系统默认输入切到 `CABLE Output (VB-Audio Virtual Cable)`，把音频播进 `CABLE Input`（WASAPI），微信的「麦克风」就录到了 → 发出去成一条语音条。
- 仓库自带通用脚本：`voice/wx_voice_send.py --text "英文文本"`（环境变量 `FISH_API_KEY` 必填），流程：TTS → 播 → 挪窗口 → 点「发语音」→ 点「发送语音」→ 恢复默认麦克风。
- **自己发的语音条不能当成对方的消息**：脚本发之前 POST `http://127.0.0.1:49330/internal/expect-own-voice {"count":1}`，桥在 `read_new` 里跳过下一条语音 item（`expect_own_voice` 计数）。不做这一步，桥会把语音条当 inbound 送给 cyberboss，可能把消息闸门卡死（消息全被挡）。
- 踩坑：ToDesk Virtual Audio 不是回环（播进去麦克风端听不到，只有底噪嗡嗡）；Windows「立体声混音」常被禁用；VB-Cable 才是对的那根线。TTS 原文件峰值偏低（约 -6dB）时，回环后被微信再压一遍会发糊——播放前先做峰值归一化。

## 许可证

[MIT](LICENSE)
