# 朋友圈教程（让 AI 发/读/赞/评微信朋友圈）

`wxrpa_moments.py` 是 PC 微信朋友圈窗口的 UI 自动化脚本：读朋友圈列表、发图文动态、点赞、评论、回复评论、截图。

它和 wxrpa-bridge 共用同一台电脑上的同一个微信客户端（当前登录的号就是发朋友圈的号），不需要额外登录。

前提：
- 微信 PC 端已登录（4.1.15.56 实测可用；4.1.8 也测过）
- 用 wxrpa-bridge 的 venv python 跑（依赖都有）
- 操作期间**鼠标键盘别动**：脚本靠点击坐标 + 强制置前，会被真人操作打断

---

## 命令一览

```powershell
cd wxrpa-bridge

# 读朋友圈列表（作者 / 文字 / 图片数 / 时间）
.\.venv\Scripts\python.exe -X utf8 wxrpa_moments.py list

# 发一条图文动态（必须带一张图；文案可为空字符串）
.\.venv\Scripts\python.exe -X utf8 wxrpa_moments.py post "今天的雪很好看" --image D:\pics\snow.png

# 给列表里第 0 条点赞（0 = 最上面那条，从 0 数）
.\.venv\Scripts\python.exe -X utf8 wxrpa_moments.py like 0

# 评论第 0 条
.\.venv\Scripts\python.exe -X utf8 wxrpa_moments.py comment 0 "好漂亮！"

# 回复某条评论（要先用 shot 截图标出那条评论的坐标 x,y）
.\.venv\Scripts\python.exe -X utf8 wxrpa_moments.py reply 245,1098 "谢谢夸奖"

# 把朋友圈窗口截成位图（传路径；不传存到临时目录）
.\.venv\Scripts\python.exe -X utf8 wxrpa_moments.py shot D:\pics\moments.png
```

---

## 每个命令怎么工作（以及怎么用）

### `list` — 读朋友圈

如果朋友圈窗口没开，脚本会自动打开它。输出形如：

```
朋友圈窗口 0x...，动态 3 条：
[0] 陆深  我们见的第一场雪。冷是冷了点，手是暖的。 [图片x1] 刚刚
[1] 某某  文字... [图片x3] 3小时前
```

每条前面 `[i]` 就是后面 `like` / `comment` 用的序号，**0 是最上面那条**。

### `post` — 发图文动态

```powershell
.\.venv\Scripts\python.exe -X utf8 wxrpa_moments.py post "文案文字" --image "绝对路径\图.png"
```

脚本流程：打开朋友圈窗口 → 点右上角相机「发表」→ 弹 Windows「选择文件」对话框 → 填图片路径并确认 → 等「发表」编辑面板出现 → 填文案 → 点面板上的「发表」→ 确认面板消失=发成功。

注意：
- 目前一次只能带**一张图**（`--image` 单文件）
- 图片路径用绝对路径，带中文/空格都可以
- 文案里有表情、换行都行（走 UIA 设文本，不是模拟打字）

### `like` / `comment` — 点赞和评论

```powershell
.\.venv\Scripts\python.exe -X utf8 wxrpa_moments.py like 0
.\.venv\Scripts\python.exe -X utf8 wxrpa_moments.py comment 0 "文字"
```

原理：朋友圈动态的「··」是自绘按钮，UIA 里没有；脚本按动态条目矩形右下角的固定偏移（right-56, bottom-22）去点，弹出的小菜单左半边是「赞」、右半边是「评论」。评论框也是自绘的：点评论区中间聚焦 → 剪贴板粘贴文字 → 点右下角绿色「发送」。

注意：
- 只能操作**当前朋友圈窗口里能看到**的动态（列表是滚动的；看不到的条目序号取不到）
- 评论/点赞要求窗口在前台，脚本会强制置前（会短暂抢一下焦点，跑的时候别动鼠标）

### `reply` — 回复评论

给别人的某条评论回复时，UIA 拿不到那条评论的精确位置，所以要先用 `shot` 截图，自己看截图量出那条评论的像素坐标：

```powershell
.\.venv\Scripts\python.exe -X utf8 wxrpa_moments.py shot D:\pics\moments.png
# 打开 D:\pics\moments.png，看要回复的那条评论在截图里的坐标 (x, y)
.\.venv\Scripts\python.exe -X utf8 wxrpa_moments.py reply 245,1098 "回复内容"
```

坐标用物理像素（脚本开头设了 DPI aware，UIA 给的位置也是物理像素）。

### `shot` — 窗口截图

```powershell
.\.venv\Scripts\python.exe -X utf8 wxrpa_moments.py shot D:\pics\moments.png
```

用 PrintWindow 直接抓朋友圈窗口位图，窗口被别的窗口挡住也没关系。

---

## 踩过的坑

- 朋友圈是**独立的 Qt 窗口**（标题「朋友圈」/ class 含 `Qt51514QWindowIcon`），不是主窗口的一部分；UIA 能读到 `sns_list` 的条目名（作者 + 文字 + 包含 N 张图片 + 时间）
- 主窗口左侧的「朋友圈」按钮用 `click_input` 点（UIA Invoke 无效）；「发表」按钮同理，Invoke 无效必须真点
- 「发表」→ 弹的是 Windows 标准文件对话框 `#32770`（文件名 Edit `auto_id=1148`，打开按钮 `auto_id=1`）
- 发完之后检查 `SnsPublishPanel` 是否还挂着：还挂着=没发出去，会报错
- **朋友圈窗口最小化 = 微信会直接把它关掉**（动态不会丢，重开就行）
- 所有点击都要求窗口在前台；脚本用 `AttachThreadInput` 强制置前，过程中会抢焦点
- 屏幕缩放 / 多显示器不影响：坐标统一按 UIA 的物理像素走（进程开头 `SetProcessDpiAwareness(2)`）
- 微信一更新（尤其是大版本），自绘按钮的坐标比例可能变，需要重新对坐标

## 常见问题

**Q：脚本点了「发表」但报错「点了发表但面板还在」？**
A：可能图片太大还在加载，或文案太长。等一会重试一次；还是不行就看是不是微信弹了别的确认框。

**Q：`like` / `comment` 点错条目了？**
A：先 `list` 确认序号。列表刷新后序号会变，每次操作前现查一遍。

**Q：`reply` 的坐标怎么量？**
A：用 `shot` 出图后用画图/看图软件看光标坐标；或者手机截图放到电脑上对照。坐标是相对于整张截图左上角的物理像素。
