# 从零把微信小号接进 cyberboss（wxrpa-bridge 安装教程）

这份教程带你从一台干净的 Windows 电脑开始，用 wxrpa-bridge 把一个**微信小号**的独立聊天窗口接成 cyberboss 的 weixin 通道。

> ⚠️ 开始之前先知道两件事：
> 1. 本桥靠 Windows UI 自动化（UIA）读写微信窗口，**用你自己的小号**，只跟自己/自己的好友聊；不要拿来群发、营销或骚扰别人。
> 2. 它不是一个官方接口，微信更新可能随时让它失效（比如 4.2 的 UIA 树就读不到了）。出问题先看本文最后一节。

---

## 0. 准备清单

- Windows 10 / 11（x64）
- 微信 Windows 版 **4.1.15.56** 安装包（4.2 不行；4.1.8 会被提示「版本过低」强制升级）
- Python 3.11+（推荐 3.13）
- `ffmpeg`（在 PATH 里能执行）
- 已经能跑起来的 cyberboss（上游：<https://github.com/WenXiaoWendy/cyberboss>）
- 一个**小号**（推荐），和用来跟它聊的主号

---

## 1. 装微信、开讲述人、登录小号

### 1.1 开 Windows 讲述人（必须）

微信 4.1+ 的 UIA 消息树要靠系统「讲述人 Narrator」才暴露出来，而且**要先开讲述人，再启动微信**。

- 方式一：设置 → 辅助功能 → 讲述人 → 打开
- 方式二：`Win + Ctrl + Enter`

打开后可以确认一下状态（PowerShell）：

```powershell
Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options\Weixin.exe" -ErrorAction SilentlyContinue
```

（不用管这项存不存在，只要讲述人是开着的即可，也可以看任务管理器里有没有 `Narrator.exe`。）

### 1.2 安装微信 4.1.15.56 并登录小号

**下载官方安装包**（腾讯 CDN 直链，256,569,752 字节，2026-10 的包）：

```
https://dldir1v6.qq.com/weixin/Universal/Windows/WeChatWin_4.1.15.exe
```

下载后先校验 SHA-256，确认没下错版本（PowerShell）：

```powershell
Get-FileHash .\WeChatWin_4.1.15.exe -Algorithm SHA256
# 应该等于：
# 4422BAD98617DD095005C7879B2190F188FFA9AD6ABF79E075358CF981A3D9E4
```

双击运行安装。装完在微信「设置 → 关于微信」里确认版本号是 **4.1.15.56**。

- 如果直链哪天失效了：到本仓库的 Releases / Issues 里看看有没有人补新链接，或者自己搜「微信 4.1.15.56 Windows 安装包」，**务必要是 4.1.15 这一版**。
- 装完之后**不要点升级**（升到 4.2 的 UIA 树就读不到了，只能卸载重装）。

### 1.3 打开「独立聊天窗口」

在微信主窗里，找到会话列表里你要接入的那个聊天（主号或者某个好友），**双击 / 点开它**，会弹出一个单独的聊天窗口，窗口标题就是对方在你这边的备注名（比如 `Lucia`）。

这个窗口标题就是后面配置里的 `FRIEND`。

> 窗口可以先别管它在屏幕的什么地方：桥起来之后会自动把它挪到屏幕外（负坐标），不会挡你干活，UIA 照样能读。

---

## 2. 下载并安装依赖

```powershell
git clone https://github.com/Dc-maker-dev/wxrpa-bridge.git
cd wxrpa-bridge
```

> 没装 git？在仓库页面点绿色 **Code → Download ZIP**，解压后 `cd` 进那个目录，效果一样。
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

---

## 3. 改配置

所有配置都是各文件顶部的常量，用记事本 / VS Code 打开改就行。

### `wxrpa_bridge.py`

| 常量 | 改成什么 | 例子 |
|---|---|---|
| `FRIEND` | 独立聊天窗口的标题（对方的备注名） | `"Lucia"` |
| `SELF_NAME` | 你自己（小号）的昵称 | `"Hycia"` |
| `SENDER_ID` | 一个你自己起的字符串，代表这条会话 | `"o9cq80zBGh4rQ84mhhqscbk1JKHA@im.wechat"`（可随意自定义，只要和 cyberboss 那边一致） |
| `PORT` | 桥的端口，默认 49330，不冲突就不用动 | `49330` |

### `wxrpa_media.py`

| 常量 | 改成什么 | 说明 |
|---|---|---|
| `WECHAT_ROOT` | 微信聊天文件根目录 | 例如 `D:\微信\xwechat_files`（微信设置 → 文件管理 里能看到实际路径） |
| `DESCRIBE_SCRIPT` | 识图脚本路径 | 仓库自带 `describe_image.py`，默认用同目录那份，不用改；想换自己的脚本就设环境变量 `WXRPA_DESCRIBE_SCRIPT` |

### 识图脚本（describe_image.py）配置

仓库根目录的 `describe_image.py` 会把收到的图片/表情包交给一个 OpenAI 兼容的视觉模型写成中文描述。用环境变量配置：

```powershell
$env:DEEPSEEK_API_KEY = "你的视觉模型 API key"
$env:DEEPSEEK_BASE_URL = "https://api.deepseek.com"     # 可换成任何 OpenAI 兼容地址
$env:DEEPSEEK_VISION_MODEL = "deepseek-flash"            # 默认值，可换别的视觉模型
```

可以单独测一下：

```powershell
.\.venv\Scripts\python.exe describe_image.py "D:\某张图.png" --compact
.\.venv\Scripts\python.exe describe_image.py "D:\某张图.png" --ocr
```

不配的话，图片/表情仍能收到，只是内容会退化成「[她发了一张图片]」这类占位文本。

### `wxrpa_image.py`

| 常量 | 改成什么 | 说明 |
|---|---|---|
| `RELAY_ENV` | 外部鉴权 env 文件 | 可选，不用发图功能可以不动 |

---

## 4. 启动桥

先直接启动看效果：

```powershell
.\.venv\Scripts\python.exe -u wxrpa_bridge.py
```

看到类似输出就说明连上窗口了：

```
iLink emulation listening on 127.0.0.1:49330, friend=Lucia
attached, baseline N items
```

再开一个终端验证：

```powershell
curl http://127.0.0.1:49330/
```

返回 `{"ok": true, "service": "wxrpa-bridge", "friend": "Lucia", "attached": true, ...}` 就对了。

日常使用推荐用**看门狗**托管（桥挂了/卡了自动重启）：

```powershell
.\.venv\Scripts\python.exe -u wxrpa_watchdog.py
```

日志在 `%USERPROFILE%\.wxrpa-bridge.log` 和 `%USERPROFILE%\.wxrpa-watchdog.log`。

### 开机自启（可选）

```powershell
schtasks /Create /TN wxrpa-watchdog /SC ONLOGON /TR "powershell -WindowStyle Hidden -Command \"& 'D:\path\to\wxrpa-bridge\.venv\Scripts\python.exe' -u 'D:\path\to\wxrpa-bridge\wxrpa_watchdog.py'\""
```

（把路径换成你的实际目录。）

---

## 5. 接上 cyberboss

cyberboss 这边的 weixin 适配器账号配置在 `%USERPROFILE%\.cyberboss\accounts\<account>.json`。按 cyberboss 自己的说明配好账号后，检查两处：

1. `baseUrl` 改成 `http://127.0.0.1:49330`（之前如果指向别的地方，本地桥会顶替它）
2. 让会话里的 `userId` 和你 `wxrpa_bridge.py` 里的 `SENDER_ID` 对得上（对照 cyberboss 的账号模板/日志里的 `user=...`）

然后启动（或重启）cyberboss。

---

## 6. 验证

1. 用主号在微信里给小号发一句「你好」
2. 看桥日志：应该出现 `queued seq=... kind=文本 text='你好'`
3. 看 cyberboss 日志：应该看到消息进入会话并回复
4. 回复应出现在微信的独立聊天窗口里；日志出现 `sent: ...`

能走通一来一回，就接好了。

---

## 7. 常见问题（FAQ）

**Q：登录后微信弹「当前微信版本过低」/ 被强制升级？**
A：用 4.1.15.56。已经升到 4.2 的话 UIA 树不可读，只能卸载重装 4.1.15.56（装之前先备份聊天文件）。

**Q：日志里 `attached, baseline 0 items` 或一直读不到消息？**
A：按顺序排查：
1. 讲述人开了吗？要先开讲述人，再关掉微信重新打开。
2. 独立聊天窗口是不是被最小化了？最小化读不到消息列表，要普通窗口（桥自己会把它挪到屏幕外，不用你手动最小化）。
3. `FRIEND` 是否和窗口标题一模一样（包括空格、emoji）？

**Q：对方发超长消息，桥没收到 / 看门狗老重启？**
A：4.1.15 的 UIA 列表是虚拟化的，超长消息会把旧消息挤出视口。当前代码在快照对不上时会取「窗口最后一条文本」兜底。如果仍有漏收，看桥日志里 `snapshot no overlap` 的记录。

**Q：表情包/图片收到的是「[图片]」没有内容？**
A：需要配 `DESCRIBE_SCRIPT`（一个命令行识图脚本），并且 `WECHAT_ROOT` 指向微信的数据目录。首次解密图片需要的 AES key 从 Weixin.exe 内存扫描，自动缓存到 `image_aes_key.txt`；重新登录微信后失效会自动重扫。

**Q：发出去的消息重复 / 自己的话变成对方的消息回灌？**
A：已在 4.1.15 适配里处理（按行验证、`own_sent`、发送后刷 baseline）。如果还遇到，把日志里 `send verify failed` / `snapshot no overlap` 那段贴到 issue。

**Q：语音条？**
A：微信 4.1.9+ 支持「发语音」。本仓库不包含发语音的脚本，需要的链路是：TTS 音频 → VB-Cable 虚拟声卡回环 → 微信点「发语音」录音 → 点「发送语音」。发之前先 POST `http://127.0.0.1:49330/internal/expect-own-voice` `{"count":1}`，让桥知道这条语音是自己发的、别当成对方消息入队。详见 README 的「语音条」一节。

**Q：会不会封号？**
A：这是基于 UI 自动化的非官方方式，微信随时可能调整。请用小号、只做正常聊天用途、不要高频群发。

---

## 下一步

- 接上 Cyberboss（让消息真的有人回）：[docs/CYBERBOSS.md](CYBERBOSS.md)
- 让 AI 发语音条：[docs/VOICE.md](VOICE.md)
- 让 AI 发/看朋友圈：[docs/MOMENTS.md](MOMENTS.md)
