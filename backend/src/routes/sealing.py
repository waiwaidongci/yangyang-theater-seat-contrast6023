"""``sealing`` 命名的路由别名模块；规范路由在 :mod:`src.routes.walkthrough`。

应用已在 ``src.app`` 中包含 ``walkthrough.router``（其上同时注册了本模块
术语对应的全部路径）。此模块仅为按 ``sealing`` 名称导入的调用方提供同一 router。
"""
from src.routes.walkthrough import router  # noqa: F401

__all__ = ["router"]
