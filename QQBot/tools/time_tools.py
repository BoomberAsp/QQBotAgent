from datetime import datetime


def get_time() -> str:
    """Return the current date and time."""
    now = datetime.now()
    weekday = ['一', '二', '三', '四', '五', '六', '日'][now.weekday()]
    return f"当前时间: {now.strftime('%Y年%m月%d日 %H:%M:%S')} (星期{weekday})"
