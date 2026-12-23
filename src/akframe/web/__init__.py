"""AFC PRTS Studio — 现代桌面 WebView 前端套件。"""

from .bridge import StudioBridge
from .desktop import DesktopWindowHost, find_app_browser
from .server import StudioApp, StudioServer

__all__ = [
    'DesktopWindowHost',
    'StudioApp',
    'StudioBridge',
    'StudioServer',
    'find_app_browser',
]
