# 语音条教程（让 AI 用微信语音说话）

wxrpa-bridge 只负责「发出去」；要让微信里收到一条真正的语音条（不是文件、不是文字），完整链路是：

```
文字 ──► TTS（Fish Audio）──► mp3
                              │
                    VB-Cable 虚拟声卡回环
        （系统默认录音设备临时切到 CABLE Output，
          音频播进 CABLE Input，微信就把「麦克风」里听到的录下来）
                              │
       微信独立聊天窗：点「发语音」开始录 → 播完 → 点「发送语音」
                              │
                    POST /internal/expect-own-voice
                  （告诉桥：下一条语音是自己发的，别当成对方消息）
```

前提：微信 **4.1.9 以上** 才有「发语音」按钮；本仓库适配的 **4.1.15.56** 是**点一下「发语音」开始录**（不是按住说话），录完界面出现「发送语音」按钮，再点它才发出去。

---

## 第 1 步：安装 VB-Cable 虚拟声卡

Windows 上没有现成的「把音频当成麦克风输入」的办法，要用虚拟声卡做回环。

1. 打开 <https://vb-audio.com/Cable/>，下载 `VBCABLE_Driver_Pack45.zip`（或页面上的最新版）
2. 解压到一个临时目录
3. **右键 → 以管理员身份运行** `VBCABLE_Setup_x64.exe` → 点 `Install Driver`
4. 重启电脑

装好之后在「声音设置 → 更多声音设置」里能看到：
- 播放设备里多了一个 **CABLE Input**
- 录制设备里多了一个 **CABLE Output**

> 踩坑：
> - **ToDesk / 向日葵之类的虚拟音频设备不是回环**，播进去后麦克风端听不到，只会录到嗡嗡底噪；一定要用 VB-Cable。
> - Windows 自带的「立体声混音」经常是禁用状态、而且启用不了，也别指望它。

## 第 2 步：装 Python 依赖

用 wxrpa-bridge 的 venv 装语音额外依赖（`sounddevice` 播音频、`soundfile` 读 mp3、`pycaw` 切系统默认麦克风）：

```powershell
cd wxrpa-bridge
.\.venv\Scripts\python.exe -m pip install -r voice\requirements-voice.txt
```

## 第 3 步：准备 TTS

仓库里的 `voice/fish_tts.py` 是一个最小的 [Fish Audio](https://fish.audio) 封装。

1. 在 Fish Audio 官网注册账号，进入 API Keys 页面，创建一个 key
2. 设置环境变量（PowerShell 当前窗口有效）：

```powershell
$env:FISH_API_KEY = "你的 key"
```

可选环境变量：

| 变量 | 作用 | 默认 |
|---|---|---|
| `FISH_MODEL_ID` | 音色（reference_id） | 仓库作者用的音色；换成你自己在 Fish 上挑的音色 id |
| `FISH_SPEED` | 语速 | `0.85` |
| `FISH_PROXY` | HTTP 代理，比如 `http://127.0.0.1:7897` | 不走代理 |

`fish_tts.py` 里的参数：`temperature` 0.95、`top_p` 0.8、`prosody.speed`、`normalize_loudness: true`。语速和情绪强度就调这几个。Fish Audio 的文本里还可以直接写方括号内联标签，比如 `[chuckling]`、`[warm and playful]`、`[softly]`，它们是开放域标签，模型会照着演。

> 也可以不用 Fish：把 `wx_voice_send.py` 的 `--text` 分支换成你自己的 TTS（输出 mp3/wav 都行），或者直接传音频文件：`wx_voice_send.py D:\your\voice.mp3`。

## 第 4 步：跑发送脚本

```powershell
cd wxrpa-bridge
.\.venv\Scripts\python.exe -X utf8 voice\wx_voice_send.py --text "Hey baby... can you hear me? It's me."
```

脚本做的事（按顺序）：

1. 调 `fish_tts.tts()` 把文字合成成 `voice/voice_out/voice_<时间戳>.mp3`
2. POST `http://127.0.0.1:49330/internal/expect-own-voice` `{"count": 1}`，告诉桥「下一条语音是自己发的」
3. 把微信独立聊天窗口（标题 `FRIEND`，默认 Lucia，可用环境变量 `WXRPA_FRIEND` 改）临时挪到屏幕里，因为窗口平时停在屏幕外坐标、点不到
4. 把系统默认录音设备切到 `CABLE Output`
5. 点窗口里的「发语音」按钮开始录音
6. 把音频播到 `CABLE Input`（WASAPI），微信通过虚拟声卡「听到」整段语音
7. 点「发送语音」按钮，等几秒让微信上传完
8. `finally`：把默认录音设备切回物理麦克风，把窗口挪回原来的屏幕外位置

发完微信里就会多出一条语音条。

## 第 5 步：调效果

- **语速**：改 `FISH_SPEED`，0.83~0.87 之间比较自然；太慢会拖，太快像念稿
- **情绪**：`temperature` 往 0.9~1.0 拉，语气起伏会大一点；文本里加 `[laughing]` 之类标签
- **糊 / 不清楚**：脚本里已经做了峰值归一化（把音量拉到 0.9）。TTS 原文件峰值只有 -6dB 左右的话，经虚拟声卡再被微信低码率压缩一遍会明显发糊，所以这一步很重要。不要再去 `volume=20dB` 式猛拉（会削波失真，之前踩过）
- **没声音 / 回复的是别人的录音**：确认第 4 步中间「默认录音设备」真的切过去了；确认微信窗口不在最小化状态

---

## 常见问题

**Q：点了「发语音」但一直没出现「发送语音」按钮？**
A：看窗口是不是被最小化或被别的窗口抢了焦点。脚本会把窗口挪进屏幕并点击，但如果同时有人动鼠标，可能失败，重跑一次。

**Q：发出去的语音条被桥当成对方的消息，回复乱了 / 消息全被挡？**
A：发之前有没有走 `/internal/expect-own-voice`？没有的话桥会把这条语音当 inbound 送进 cyberboss，可能触发一轮对话甚至把消息闸门卡住（就是「inbound blocked gate=true」）。

**Q：为什么语音条听起来还是有点闷？**
A：微信语音条本身是低码率压缩（SILK 格式），这是微信的限制。能做的优化就是把输入电平拉满、少破坏动态（别削波），剩下的交给微信编码器。

**Q：语音条能发给多个人吗？**
A：脚本操作的是「独立聊天窗口」里打开的会话，所以只能发给 `FRIEND` 对应的那一个人。换人要先在微信里把独立聊天窗口切到对方。
