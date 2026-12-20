# -*- coding: utf-8 -*-
"""Fish Audio TTS 最小封装（供 wx_voice_send.py 用）。

环境变量：
  FISH_API_KEY    必填，Fish Audio 的 API Key
  FISH_MODEL_ID   音色（reference_id），默认是本仓库作者用的那个音色
  FISH_PROXY      可选，HTTP 代理，例如 http://127.0.0.1:7897
  FISH_SPEED      可选，语速，默认 0.85
"""
import json
import os
import urllib.request

KEY = os.environ.get("FISH_API_KEY", "")
MODEL_ID = os.environ.get("FISH_MODEL_ID", "48d3b60cfc714b6c929d966e03046f01")
PROXY = os.environ.get("FISH_PROXY", "")
SPEED = float(os.environ.get("FISH_SPEED", "0.85"))
MODEL_HEADER = os.environ.get("FISH_MODEL_HEADER", "s2.1-pro-free")


def tts(text, out_mp3):
    """调用 Fish Audio /v1/tts，把 text 合成到 out_mp3。"""
    if not KEY:
        raise RuntimeError("请先设置环境变量 FISH_API_KEY")
    body = json.dumps({
        "text": text,
        "reference_id": MODEL_ID,
        "format": "mp3",
        "mp3_bitrate": 128,
        "normalize": True,
        "temperature": 0.95,
        "top_p": 0.8,
        "prosody": {"speed": SPEED, "volume": 0, "normalize_loudness": True},
    }).encode("utf-8")
    if PROXY:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": PROXY, "https": PROXY}))
    else:
        opener = urllib.request.build_opener()
    req = urllib.request.Request("https://api.fish.audio/v1/tts", data=body, method="POST")
    req.add_header("Authorization", "Bearer " + KEY)
    req.add_header("Content-Type", "application/json")
    req.add_header("model", MODEL_HEADER)
    resp = opener.open(req, timeout=60)
    with open(out_mp3, "wb") as f:
        f.write(resp.read())
    return out_mp3
