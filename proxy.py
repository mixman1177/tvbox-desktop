"""
本地代理服务器 —— 为视频流添加自定义请求头
解决 HTML5 播放器无法设置 User-Agent / Referer 的问题

Windows 11 兼容修正版:
- 强制 stdout/stderr 使用 UTF-8,避免 cp950 UnicodeEncodeError
- 所有输出走安全打印,绝不再崩溃
- HTTP 错误响应也做编码保护
"""

import sys
import os

# ============================================================
# Windows 11 编码修正:必须在任何输出之前执行
# ============================================================
def _init_utf8_stdio():
    """把 stdout/stderr 强制设为 UTF-8 + replace,彻底避免 cp950 崩溃"""
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
                continue
            except Exception:
                pass
        # 兜底:老版本 Python 用 TextIOWrapper 包一层
        try:
            import io
            if hasattr(stream, "buffer"):
                wrapped = io.TextIOWrapper(
                    stream.buffer, encoding="utf-8", errors="replace", line_buffering=True
                )
                if stream is sys.stdout:
                    sys.stdout = wrapped
                else:
                    sys.stderr = wrapped
        except Exception:
            pass

_init_utf8_stdio()

# Windows 控制台代码页切到 UTF-8(仅影响当前进程控制台,失败不影响运行)
if os.name == "nt":
    try:
        os.system("chcp 65001 >nul 2>&1")
    except Exception:
        pass

# ============================================================
# 依赖导入(必须在编码初始化之后)
# ============================================================
import threading
import urllib.parse
import urllib.request
from http.server import HTTPServer, BaseHTTPRequestHandler


def _safe_print(msg: str) -> None:
    """安全输出:任何编码问题都不会抛异常"""
    try:
        print(msg, flush=True)
    except (UnicodeEncodeError, UnicodeError):
        try:
            sys.stdout.buffer.write(msg.encode("utf-8", errors="replace") + b"\n")
            sys.stdout.buffer.flush()
        except Exception:
            pass
    except Exception:
        pass


class ProxyHandler(BaseHTTPRequestHandler):
    """代理请求处理器"""

    # 协议版本,支持 keep-alive 与更完整的 header 处理
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self._handle()

    def do_HEAD(self):
        self._handle(head_only=True)

    def _send_error_safe(self, code: int, message: str) -> None:
        """安全发送错误响应,避免错误信息本身触发编码异常"""
        try:
            self.send_error(code, message)
        except (UnicodeEncodeError, UnicodeError):
            try:
                self.send_error(code, "Proxy error")
            except Exception:
                pass
        except Exception:
            pass

    def _handle(self, head_only: bool = False):
        try:
            # 解析查询参数
            parsed = urllib.parse.urlparse(self.path)
            params = urllib.parse.parse_qs(parsed.query)

            target_url = params.get("url", [None])[0]
            if not target_url:
                self._send_error_safe(400, "Missing url parameter")
                return

            user_agent = params.get("ua", [None])[0]
            referer = params.get("ref", [None])[0]

            # 构建请求头
            headers = {}
            if user_agent:
                headers["User-Agent"] = user_agent
            else:
                headers["User-Agent"] = (
                    "Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36"
                )
            if referer:
                headers["Referer"] = referer

            # 支持 Range 请求(视频拖动进度条)
            range_header = self.headers.get("Range")
            if range_header:
                headers["Range"] = range_header

            # 发起请求
            req = urllib.request.Request(target_url, headers=headers, method="GET")
            resp = urllib.request.urlopen(req, timeout=30)

            # 返回响应头
            self.send_response(resp.status)
            for key in (
                "Content-Type",
                "Content-Length",
                "Content-Range",
                "Accept-Ranges",
                "Cache-Control",
            ):
                val = resp.headers.get(key)
                if val:
                    self.send_header(key, val)
            self.send_header("Access-Control-Allow-Origin", "*")
            # HTTP/1.1 keep-alive 需要明确长度,这里避免客户端卡住
            self.send_header("Connection", "close")
            self.end_headers()

            if head_only:
                return

            # 流式传输响应体
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
            self.wfile.flush()

        except Exception as e:
            # 异常信息可能含非 cp950 字符,走安全发送
            self._send_error_safe(502, f"Proxy error: {e}")

    def log_message(self, format, *args):
        # 静默日志(避免 cp950 下 BaseHTTPRequestHandler 内部写日志崩溃)
        pass


class ProxyServer:
    """代理服务器"""

    def __init__(self, host: str = "127.0.0.1", port: int = 9978):
        self.host = host
        self.port = port
        self._server = None  # type: HTTPServer | None
        self._thread = None  # type: threading.Thread | None

    def start(self):
        """在后台线程启动代理服务器"""
        try:
            self._server = HTTPServer((self.host, self.port), ProxyHandler)
            self._thread = threading.Thread(
                target=self._server.serve_forever, daemon=True
            )
            self._thread.start()
            _safe_print(
                f"[Proxy] 代理服务器已启动: http://{self.host}:{self.port}"
            )
        except OSError:
            # 端口被占用, 尝试下一个端口
            self.port += 1
            self.start()

    def stop(self):
        if self._server:
            try:
                self._server.shutdown()
            except Exception:
                pass
            try:
                self._server.server_close()
            except Exception:
                pass
            self._server = None
        if self._thread and self._thread.is_alive():
            try:
                self._thread.join(timeout=2)
            except Exception:
                pass
            self._thread = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def build_proxy_url(self, target_url: str, ua: str = "", ref: str = "") -> str:
        """构建代理 URL"""
        params = {"url": target_url}
        if ua:
            params["ua"] = ua
        if ref:
            params["ref"] = ref
        query = urllib.parse.urlencode(params)
        return f"{self.base_url}/?{query}"
