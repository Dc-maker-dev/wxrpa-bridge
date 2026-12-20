#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""describe_image.py — 给 wxrpa-bridge 用的识图脚本（图片 → 中文文字描述 / OCR）。

用法（wxrpa_media.py 就是这样调的）：
    python describe_image.py <图片路径> --engine deepseek --compact
    python describe_image.py <图片路径> --ocr
    python describe_image.py <图片路径> --model 你的视觉模型名

配置（环境变量）：
    DEEPSEEK_API_KEY        必填（或者装过 cc-switch 时自动读当前 provider 的 token）
    DEEPSEEK_BASE_URL       OpenAI 兼容接口地址，默认 https://api.deepseek.com
    DEEPSEEK_VISION_MODEL   模型名，默认 deepseek-flash
    VISION_MODEL            同 DEEPSEEK_VISION_MODEL（旧名字，兼容）

任何 OpenAI 兼容的视觉模型接口都可以用（把 BASE_URL / MODEL / KEY 换成对应的即可）。
依赖：标准库；--compact 时额外需要 Pillow。
"""
import argparse
import base64
import io
import json
import os
import sqlite3
import sys
import urllib.request

try:
    from PIL import Image, ImageOps
except Exception:  # pragma: no cover
    Image = None
    ImageOps = None

DEFAULT_MODEL = "deepseek-flash"


def _resolve_config():
    """(api_key, base_url, model) — 优先环境变量，其次 cc-switch 当前 provider。"""
    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    base_url = os.environ.get("DEEPSEEK_BASE_URL", "").strip().rstrip("/")
    model = (os.environ.get("DEEPSEEK_VISION_MODEL") or os.environ.get("VISION_MODEL") or DEFAULT_MODEL).strip() or DEFAULT_MODEL

    if not (api_key and base_url):
        try:
            db_path = os.path.expanduser("~/.cc-switch/cc-switch.db")
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            try:
                row = con.execute(
                    "SELECT settings_config FROM providers WHERE app_type='claude' AND is_current=1 LIMIT 1"
                ).fetchone()
            finally:
                con.close()
            if row and row[0]:
                env = (json.loads(row[0]) or {}).get("env") or {}
                if not api_key:
                    api_key = str(env.get("ANTHROPIC_AUTH_TOKEN") or "").strip()
                if not base_url:
                    base_url = str(env.get("ANTHROPIC_BASE_URL") or "").strip().rstrip("/")
        except Exception:
            pass

    if base_url.endswith("/anthropic"):
        base_url = base_url[: -len("/anthropic")]
    base_url = base_url.rstrip("/") or "https://api.deepseek.com"
    return api_key, base_url, model


def _data_url(image_path, compact=False):
    if compact and Image is not None:
        with Image.open(image_path) as original:
            im = ImageOps.exif_transpose(original).convert("RGB")
            im.thumbnail((1600, 1600))
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=88, optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode()
        return f"data:image/jpeg;base64,{b64}"
    with open(image_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    ext = os.path.splitext(image_path)[1].lower()
    mime = "image/png" if ext == ".png" else "image/jpeg"
    return f"data:{mime};base64,{b64}"


def _chat(image_path, text, max_tokens=1200, model=None, compact=False):
    api_key, base_url, default_model = _resolve_config()
    if not api_key:
        raise RuntimeError("没找到视觉 API key：请设置环境变量 DEEPSEEK_API_KEY（以及 DEEPSEEK_BASE_URL）")
    payload = {
        "model": model or default_model,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": _data_url(image_path, compact=compact)}},
        ]}],
        "max_tokens": max_tokens,
        # 描述/OCR 需要可见文字，不需要推理预算
        "thinking": {"type": "disabled"},
    }
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        resp = json.loads(r.read().decode("utf-8"))
    content = resp["choices"][0]["message"].get("content")
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("视觉模型返回了空内容")
    return content


def describe(image_path, model=None, compact=False):
    prompt = (
        "请详细描述这张图片，用 3~6 句中文：\n"
        "1) 主体是什么、在做什么；\n"
        "2) 画面布局和主要元素的位置关系；\n"
        "3) 颜色、光线和整体氛围；\n"
        "4) 图中可见的文字请逐字照抄（保留原文；看不清的标 [不确定]；没有文字就不写这一项）。\n"
        "要具体、不遗漏细节，不要空泛套话。"
    )
    return _chat(image_path, prompt, max_tokens=1200, model=model, compact=compact)


def ocr(image_path, model=None, compact=False):
    prompt = (
        "请逐字提取这张图片中所有可见文字，按阅读顺序输出，保留原换行；"
        "不要翻译、不要总结、不要补全、不要解释；"
        "看不清的字用 [不确定] 标记；没有文字就回复：（无文字）。"
    )
    return _chat(image_path, prompt, max_tokens=4000, model=model, compact=compact)


def main():
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description="图片描述 / OCR（wxrpa-bridge 识图脚本）")
    p.add_argument("image", help="图片路径")
    p.add_argument("--model", default=None, help="视觉模型名（默认读 DEEPSEEK_VISION_MODEL / deepseek-flash）")
    p.add_argument("--engine", default="deepseek", help="兼容参数，忽略")
    p.add_argument("--ocr", action="store_true", help="只逐字提取图片文字，不做概括")
    p.add_argument("--compact", action="store_true", help="先压缩到最长边 1600 像素再发（省 token）")
    args = p.parse_args()

    if not os.path.exists(args.image):
        print(f"文件不存在: {args.image}", file=sys.stderr)
        sys.exit(1)
    if args.ocr:
        print(ocr(args.image, model=args.model, compact=args.compact))
    else:
        print(describe(args.image, model=args.model, compact=args.compact))


if __name__ == "__main__":
    main()
