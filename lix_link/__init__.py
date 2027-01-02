"""Lix Link（多端互联）节点端独立实现。

协议版本：lix-link/1.0。仅使用 Python 标准库 + websockets，完全独立于
lix-apk、bridge_server.py、clawli_server.py、model_conn.py。
"""

__version__ = "1.0.0"

from lix_link.config import LixLinkConfig  # noqa: F401
