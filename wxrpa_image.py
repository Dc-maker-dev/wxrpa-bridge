"""Image input for the loopback-only wxrpa worker."""

import base64
import ctypes
import hmac
import io
import json
import re
import time
import warnings
from pathlib import Path

MAX_DATA_URL = 2_100_000
RELAY_ENV = Path('D:/path/to/my-app/body/newweb/backend/.env')


def authorized(header):
    try:
        value = re.search(r'^\s*RELAY_SECRET\s*=\s*(.+?)\s*$', RELAY_ENV.read_text(encoding='utf-8-sig'), re.M)
    except OSError:
        return False
    if not value:
        return False
    secret = value.group(1).strip('"\'')
    return len(secret) >= 20 and hmac.compare_digest(header.encode(), ('Bearer ' + secret).encode())


def receive_image(handler, sender_id, send_queue):
    import threading

    if not authorized(handler.headers.get('Authorization', '')):
        handler._json(401, {'ok': False})
        return
    try:
        length = int(handler.headers.get('Content-Length', '0'))
        if not 0 < length <= MAX_DATA_URL + 512:
            raise ValueError()
        body = json.loads(handler.rfile.read(length))
        if not isinstance(body, dict) or set(body) != {'toUserId', 'image'} or body['toUserId'] != sender_id:
            raise ValueError()
        data = body['image']
        if not isinstance(data, str) or len(data) > MAX_DATA_URL:
            raise ValueError()
        match = re.fullmatch(r'data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)', data)
        if not match:
            raise ValueError()
        pixels = base64.b64decode(match[2], validate=True)
    except (ValueError, TypeError):
        handler._json(400, {'ok': False, 'error': 'Invalid image or recipient'})
        return
    req = {'image': pixels, 'mime': match[1], 'ev': threading.Event(), 'ok': False}
    send_queue.put(req)
    completed = req['ev'].wait(timeout=40)
    handler._json(200 if completed and req['ok'] else 503, {'ok': bool(completed and req['ok'])})


def send_image(dialog, chat_list, input_edit, data, mime, seen_ids, park_window):
    import pyautogui
    import pythoncom
    import win32clipboard
    import win32gui
    from PIL import Image

    with warnings.catch_warnings():
        warnings.simplefilter('error', Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(data)) as picture:
            if picture.format != mime.upper() or picture.width * picture.height > 4_000_000:
                raise ValueError('Invalid image content')
            bmp = io.BytesIO()
            picture.convert('RGB').save(bmp, 'BMP')
    if dialog is None or input_edit.wrapper_object().get_value().strip():
        raise RuntimeError('Chat window unavailable or contains a draft')
    before = {item.element_info.runtime_id for item in chat_list.children()}
    ole = ctypes.windll.ole32
    if ole.OleInitialize(None) not in (0, 1):
        raise RuntimeError('OLE clipboard initialization failed')
    original_clipboard = None
    clipboard_sequence = ctypes.windll.user32.GetClipboardSequenceNumber
    owned_sequence = None
    try:
        for attempt in range(5):
            try:
                original_clipboard = pythoncom.OleGetClipboard()
                break
            except pythoncom.com_error as exc:
                if attempt == 4:
                    raise RuntimeError('Could not read clipboard before pasting the image') from exc
                time.sleep(0.15)
        dialog.set_focus()
        input_edit.set_focus()
        if win32gui.GetForegroundWindow() != dialog.handle:
            raise RuntimeError('The approved WeChat dialog is not focused')
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32clipboard.CF_DIB, bmp.getvalue()[14:])
        finally:
            win32clipboard.CloseClipboard()
            owned_sequence = clipboard_sequence()
        pyautogui.hotkey('ctrl', 'v')
        time.sleep(0.55)
        if win32gui.GetForegroundWindow() != dialog.handle:
            raise RuntimeError('WeChat focus changed before sending the image')
        pyautogui.hotkey('alt', 's')
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            for item in reversed(chat_list.children()):
                rid = item.element_info.runtime_id
                if rid in before:
                    break
                if 'Image' in item.class_name() or item.window_text() in ('[图片]', '图片'):
                    seen_ids.add(rid)
                    return
            time.sleep(0.25)
        raise RuntimeError('WeChat did not confirm an image in the chat list')
    finally:
        try:
            if owned_sequence is not None and clipboard_sequence() == owned_sequence:
                try:
                    pythoncom.OleSetClipboard(original_clipboard)
                except pythoncom.com_error:
                    # Restoration failure does not undo a confirmed WeChat send.
                    pass
        finally:
            ole.OleUninitialize()
            park_window()
