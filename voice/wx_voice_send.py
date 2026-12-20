# -*- coding: utf-8 -*-
"""微信发语音条（wxrpa-bridge 配套）。

链路：文字 → Fish Audio TTS → VB-Cable 回环
（系统默认输入临时切到 CABLE Output，声音播进 CABLE Input）→ 微信 4.1.15
「点一下发语音 → 播 → 点发送语音」。

用法（用 wxrpa-bridge 的 venv python 跑）：
    set FISH_API_KEY=...
    .venv\\Scripts\\python.exe -X utf8 voice\\wx_voice_send.py --text "Hey baby..."
    .venv\\Scripts\\python.exe -X utf8 voice\\wx_voice_send.py <audio.mp3|wav>

可选环境变量：
    WXRPA_BRIDGE   桥地址，默认 http://127.0.0.1:49330
    WXRPA_FRIEND   独立聊天窗口标题（默认读 wxrpa_bridge.py 的 FRIEND 同名常量不现实，这里默认 Lucia，按需改）
"""
import json
import os
import sys
import time
import urllib.request
import warnings

warnings.simplefilter("ignore")

import numpy as np
import sounddevice as sd
import soundfile as sf
import win32con
import win32gui
from pycaw.pycaw import AudioUtilities
from pycaw.utils import ERole
from pywinauto import Desktop

HERE = os.path.dirname(os.path.abspath(__file__))
BRIDGE = os.environ.get("WXRPA_BRIDGE", "http://127.0.0.1:49330")
FRIEND = os.environ.get("WXRPA_FRIEND", "Lucia")
ROLES = [ERole.eConsole, ERole.eMultimedia, ERole.eCommunications]
MEDIA = os.path.join(HERE, "voice_out")


def _find_cable_out_id():
    for d in AudioUtilities.GetAllDevices():
        try:
            if "CABLE Output" in d.FriendlyName and "Virtual Cable" in d.FriendlyName:
                return d.id
        except Exception:
            pass
    raise RuntimeError("找不到 CABLE Output（VB-Cable 没装/被禁？）")


def _find_default_mic_id(cable_id):
    """恢复用：本机物理麦克风（排除 CABLE）。"""
    fallback = None
    for d in AudioUtilities.GetAllDevices():
        try:
            if d.id == cable_id:
                continue
            if not str(d.state).endswith("Active"):
                continue
            name = d.FriendlyName or ""
            if "CABLE" in name:
                continue
            if ("麦克风阵列" in name) or ("Microphone" in name) or ("麦克风" in name):
                return d.id
            fallback = fallback or d.id
        except Exception:
            pass
    if fallback:
        return fallback
    raise RuntimeError("找不到物理麦克风（无法恢复默认录音设备）")


def _cable_play_device():
    """CABLE Input 的 WASAPI 播放设备。返回 (index, samplerate)。"""
    apis = [sd.query_hostapis(i)["name"] for i in range(len(sd.query_hostapis()))]
    for i, d in enumerate(sd.query_devices()):
        try:
            if "CABLE Input" in d["name"] and d["max_output_channels"] > 0 and "WASAPI" in apis[d["hostapi"]]:
                return i, int(d["default_samplerate"] or 48000)
        except Exception:
            pass
    raise RuntimeError("找不到 CABLE Input 播放设备")


def _mark_own_voice():
    req = urllib.request.Request(
        BRIDGE + "/internal/expect-own-voice",
        data=json.dumps({"count": 1}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    urllib.request.urlopen(req, timeout=5).read()


def _load_audio(path, target_sr):
    data, sr = sf.read(path)
    if data.ndim > 1:
        data = data.mean(axis=1)
    if sr != target_sr:
        n = int(len(data) * target_sr / sr)
        data = np.interp(np.linspace(0, len(data) - 1, n), np.arange(len(data)), data)
    data = data.astype("float32")
    # 峰值归一化到 0.9：TTS 原始峰值常常只有 -6dB，经回环再被微信低码率录音压一遍会发糊
    peak = float(np.max(np.abs(data))) if len(data) else 0.0
    if peak > 0:
        data = data * (0.9 / peak)
    return data


def send_voice(audio_path):
    """把 audio_path 作为一条微信语音发出去。"""
    dev, dev_sr = _cable_play_device()
    x = _load_audio(audio_path, dev_sr)

    cable_out = _find_cable_out_id()
    mic_realtek = _find_default_mic_id(cable_out)

    w = Desktop(backend="uia").window(title=FRIEND)
    old = w.rectangle()
    hwnd = w.wrapper_object().handle

    _mark_own_voice()  # 桥那边：这条语音是自己发的，别当成对方的消息
    win32gui.SetWindowPos(hwnd, 0, 200, 120, 0, 0, win32con.SWP_NOSIZE | win32con.SWP_NOZORDER)
    time.sleep(0.8)
    AudioUtilities.SetDefaultDevice(cable_out, roles=ROLES)
    time.sleep(0.3)
    try:
        w.child_window(title_re="发语音", control_type="Button").click_input()
        time.sleep(0.8)
        sd.play(x, dev_sr, device=dev)
        sd.wait()
        time.sleep(0.4)
        sb = w.child_window(title="发送语音", control_type="Button")
        if not sb.exists(timeout=2):
            raise RuntimeError("没出现「发送语音」按钮，录音没开始？")
        sb.click_input()
        time.sleep(4.0)
    finally:
        AudioUtilities.SetDefaultDevice(mic_realtek, roles=ROLES)
        win32gui.SetWindowPos(hwnd, 0, old.left, old.top, 0, 0, win32con.SWP_NOSIZE | win32con.SWP_NOZORDER)
    return True


def main():
    args = sys.argv[1:]
    if not args:
        print('用法: wx_voice_send.py --text "英文文本" | <audio file>')
        sys.exit(1)
    if args[0] == "--text":
        text = " ".join(args[1:]).strip()
        if not text:
            print("--text 为空")
            sys.exit(1)
        import fish_tts
        os.makedirs(MEDIA, exist_ok=True)
        path = os.path.join(MEDIA, "voice_%d.mp3" % int(time.time()))
        fish_tts.tts(text, path)
    else:
        path = args[0]
        if not os.path.exists(path):
            print("文件不存在:", path)
            sys.exit(1)
    send_voice(path)
    print("SENT " + path)


if __name__ == "__main__":
    main()
