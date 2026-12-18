# wxrpa-bridge

把 Windows 微信（4.1.15.56，UIA 可读；2026-12-18 从 4.1.8.107 升上来，4.1.8 被微信强制要求升级）的独立聊天窗口包装成一个 **iLink 兼容端点**（`127.0.0.1:49330`），喂给 cyberboss 的 weixin 适配器；
并附带收图（V2 .dat / wxgf 解密 → ffmpeg 转帧 → 识图）和看门狗自愈。

## 架构

```
cyberboss (weixin adapter, baseUrl=http://127.0.0.1:49330)
        │  iLink HTTP: /ilink/bot/getupdates (长轮询) · /ilink/bot/sendmessage
        ▼
wxrpa_bridge.py  ── UIA (pywinauto) ──►  微信独立聊天窗口（屏幕外停靠）
        │
        └─ wxrpa_media.py ─ 新图片 → .dat 解密 / wxgf 明文 temp → ffmpeg 第一帧 → describe_image.py 识图
```

## 文件

| 文件 | 作用 |
|---|---|
| `wxrpa_bridge.py` | 主桥。读：每 ~0.6s 读聊天列表整列快照，跟上一张快照按内容对齐（**不能用 runtime_id 去重**，值域窄会撞号 → 漏消息）。发：`set_text` + `Alt+S`，验证后重试 3 次。窗口停靠屏幕外（`park_window`）。 |
| `wxrpa_media.py` | 收到图片消息后：从 `msg/attach/.../Img/` 找该图 `.dat`（微信按 md5 去重，旧图要靠 `_t.dat` mtime 反推主图）；V2 = AES-128-ECB + 尾段单字节 XOR；解出来是 `wxgf`（HEVC 容器）就抽 HEVC 流 → ffmpeg 抽第一帧 → 调外部识图脚本出文字描述。AES key 从 Weixin.exe 进程内存扫，缓存到 `image_aes_key.txt`（重登会变，失效就自动重扫）。另外微信收到 wxgf 图时会在 `cache/.../ImageTemp/*_mid_temp_convert` 留一份明文，可作为备用路径。 |
| `wxrpa_watchdog.py` | 看门狗：`heartbeat.txt` 心跳（>75s 不更新 → 重启桥）+ 端口检查 + 每 60s 用独立新进程抽查聊天窗口最后一条与桥自己看的是否一致（连续 2 次不一致 → 重启桥）。桥重启后靠 `last_text.txt` 把断档期间的消息补回来。 |
| `wxrpa_image.py` | `/dwell/send-image`：把 Dwell 发来的 data-url 图片贴到微信输入框（剪贴板 + Ctrl+V + Alt+S）发出去。 |
| `click_open_image.py` / `try_open_image.py` | 调试小工具：把窗口挪出来点图片气泡看大图（好让微信把图片 AES key 载入内存）/ 用 UIA Invoke 尝试点开。 |

## 依赖

- Windows 微信 **4.1.15.56**（4.2 的 UIA 树不可见，别升 4.2；4.1+ 需要系统「讲述人 Narrator」`RunningState=1` 且先开讲述人再启微信）
- Python 3.13 虚拟环境：`pip install -r requirements.txt`
- `ffmpeg` 在 PATH 里
- 外部识图脚本 `describe_image.py`（deepseek 视觉，自己另放；在 `wxrpa_media.py` 顶部 `DESCRIBE_SCRIPT` 改路径）

## 运行

```powershell
# 直接跑桥（或交给看门狗带起）
.\.venv\Scripts\python.exe -u wxrpa_bridge.py
# 推荐：看门狗会托管桥（挂了/卡了自动拉起）
.\.venv\Scripts\python.exe -u wxrpa_watchdog.py
```

开机：计划任务 `wxrpa-watchdog`（登录时启动看门狗）。

## 配置点（都在文件顶部）

- `FRIEND` / `SELF_NAME` / `SENDER_ID` / `PORT`（`wxrpa_bridge.py`）
- `WECHAT_ROOT`（微信文件根目录）、`DESCRIBE_SCRIPT`、`KEY_FILE`（`wxrpa_media.py`）
- `wxrpa_image.py` 的 `RELAY_ENV`（读 `RELAY_SECRET` 做鉴权）
- cyberboss 侧：`~/.cyberboss/accounts/<account>.json` 的 `baseUrl` 指向 `http://127.0.0.1:49330`

## 踩过的坑

- **UIA 对象不能跨线程**：所有 UI 操作都放在同一个 worker 线程（`comtypes.CoInitialize`）。
- **`runtime_id` 会撞号**：用「整列 (class, text) 快照的后缀-前缀重叠」做去重；`seen_ids` 只留给发图确认。
- **窗口别最小化**：最小化读不到列表；停靠到屏幕外（-4000）时 UIA 仍可读。
- **连发太快会被吞**：`MIN_SEND_GAP = 0.8s`，发送后到列表里验证，失败重试。
- **日志编码**：stdout 需 `utf-8`，否则含 emoji 的消息会把 worker 线程弄崩。
- **重启后消息补回**：`last_text.txt` 记录最后看到的文本；`own_sent.json` 记住自己刚发的话，避免把自说自话当成她发来的。
- **4.1.15 换行拆条**：带 `\n` 的长消息在 4.1.15 里是「每行一个 ChatTextItemView」——整段 text 匹配不上（verify 永远失败 → 重试 3 次=重发；own_sent 整段也不匹配→自己的话被当她的消息再入队→重复回复）。do_send 按行验证，成功后立刻 `prev_snapshot = take_snapshot()` 刷 baseline（2026-12-18 事故）。

## 媒体消息

- **收到图片**（`ChatBubbleReferItemView` 文本「图片」）：`wxrpa_media` 找对应 `.dat`（V2：AES-128-ECB + XOR；解出 `wxgf` 时抽 HEVC 用 ffmpeg 取第一帧）或微信 `ImageTemp` 明文 wxgf 临时文件 → `describe_image.py` 识图 → 文本描述入队。
- **收到表情包**（文本「动画表情 [标签]」）：`cache/*/Emoticon/*/*` 是 AES-128-CBC（key=IV），key = md5(f"{seed}{wxid}EMOTICON") hex 前 16B（seed 从 Weixin.exe 内存扫，缓存到 `emoticon_key.txt`）→ 解出 png/gif/wxgf → 识图。
- **收到文件**（`ChatBubbleItemView` 文本「文件\n名字[\n状态]」）：状态会反复变（对方上传中/未下载/下载中）——过滤中间态，只在就绪时入队一次；文件落盘在 `msg/file/<YYYY-MM>/<名字>`。
- **发文件给对方**：模拟 iLink 上传链：`getuploadurl` 返回本地 `/dwell/upload?filekey=…` → 收 AES‑ECB 密文解密存 outbox → `sendmessage` type 4 `file_item` → worker 剪贴板 CF_HDROP + Ctrl+V + Alt+S 发出并验证。

## 语音条（发出，2026-12-18）

- 微信 4.1.9+ 才有「发语音」；4.1.15.56 是**点一下「发语音」开始录**（不是按住），录完界面出现「发送语音」按钮，点它才发。
- 声音走 **VB-Cable 虚拟声卡回环**：系统默认输入切到 `CABLE Output (VB-Audio Virtual Cable)`，把音频播进 `CABLE Input`（WASAPI），微信的「麦克风」就录到了 → 发出去成一条语音条。
- 脚本：`D:\path\to\my-app\scripts\wx_voice_send.py --text "英文文本"`（用 wxrpa 的 venv python 跑）。它负责：TTS → 播 → 挪窗口（Lucia 窗口停屏幕外，鼠标点不到）→ 点「发语音」→ 点「发送语音」→ 恢复默认麦克风。
- **自己发的语音条不能当成她的消息**：脚本发之前 POST `http://127.0.0.1:49330/internal/expect-own-voice {"count":1}`，桥在 `read_new` 里跳过下一条语音 item（`expect_own_voice` 计数）。不做这一步，桥会把语音条当 inbound 送给 cyberboss，可能把 turn gate 卡死（消息全被挡）。
- 踩坑：ToDesk Virtual Audio 不是回环（播进去麦克风端听不到，只有底噪嗡嗡）；Windows「立体声混音」被禁用启用不了；VB-Cable 才是对的那根线。

