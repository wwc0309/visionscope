"""适配搜索、正文抓取及外部HTTP请求。

接收受控请求和截止时间，返回规范响应、用量与技术错误。
遵守目标地址限制和应用预算，不执行未记账的隐式重试。"""

import http.client
import ipaddress
import json
import re
import socket
import ssl
from html.parser import HTMLParser
from time import monotonic
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler
from urllib.error import HTTPError, URLError

from visionscope.domain.querying import QueryFault


class _NoRedirect(HTTPRedirectHandler):
    """固定供应商端点不跟随重定向，防止凭据被转发到另一主机。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_json(url: str, payload: dict, *, headers: dict, timeout: float,
                 max_bytes: int = 2_000_000) -> dict:
    """向管理员配置的固定服务发送单次JSON请求，限制响应并清洗错误。

    此入口允许显式配置的本地模型服务器，不用于任意网页抓取。
    请求不经过环境代理、不自动重试或重定向，不在异常中暴露响应正文。
    """
    parts = urlsplit(url)
    if parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username or parts.password:
        raise ValueError('Invalid configured HTTP endpoint')
    request = Request(url, data=json.dumps(payload).encode('utf-8'),
                      headers={'Content-Type': 'application/json', **headers}, method='POST')
    try:
        with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=timeout) as response:
            data = response.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise QueryFault('RESPONSE_TOO_LARGE', '服务响应超过大小限制。')
            result = json.loads(data)
            if not isinstance(result, dict):
                raise ValueError('Expected a JSON object')
            return result
    except HTTPError as error:
        code = 'RATE_LIMITED' if error.code == 429 else 'SERVICE_HTTP_ERROR'
        raise QueryFault(code, '外部服务请求失败。', retryable=error.code in {429, 500, 502, 503, 504}) from None
    except (URLError, TimeoutError, OSError):
        raise QueryFault('SERVICE_UNAVAILABLE', '外部服务不可达或超时。', retryable=True) from None
    except (ValueError, UnicodeError):
        raise QueryFault('SERVICE_RESPONSE_INVALID', '外部服务返回格式无效。') from None


def public_url(url: str) -> str:
    """规范公开HTTP(S)页面URL，拒绝凭据、非网页端口与明显内网地址。"""
    try:
        parts = urlsplit(url)
        if (parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username or parts.password
                or parts.port not in {None, 80, 443} or len(url) > 4096):
            raise ValueError()
        host = parts.hostname.lower().rstrip('.')
        if host == 'localhost' or host.endswith(('.localhost', '.local', '.internal')):
            raise ValueError()
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None and not address.is_global:
            raise ValueError()
        return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path or '/', parts.query, ''))
    except (ValueError, TypeError):
        raise QueryFault('WEB_URL_BLOCKED', '网页地址不符合公开网络来源要求。') from None


class _ArticleParser(HTMLParser):
    """提取可见正文和标题，跳过脚本、样式与导航容器。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden, self.in_title, self.parts, self.title = [], False, [], []

    def handle_starttag(self, tag, attrs):
        if tag in {'script', 'style', 'noscript', 'nav', 'svg'}:
            self.hidden.append(tag)
        if tag == 'title':
            self.in_title = True
        if tag in {'p', 'div', 'li', 'br', 'h1', 'h2', 'tr'} and not self.hidden:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()
        if tag == 'title':
            self.in_title = False

    def handle_data(self, data):
        if not self.hidden:
            (self.title if self.in_title else self.parts).append(data)


class PublicPageFetcher:
    """逐跳校验公开地址并固定已验证IP连接，阻断重定向和DNS重绑定越界。"""

    def __init__(self, *, max_bytes: int = 1_000_000, max_chars: int = 12_000, max_redirects: int = 3):
        """配置正文资源限制；每个实际HTTP请求消耗一次fetch额度。"""
        if any(type(v) is not int or v < 1 for v in (max_bytes, max_chars)) or not 0 <= max_redirects <= 5:
            raise ValueError('Invalid page limits')
        self.max_bytes, self.max_chars, self.max_redirects = max_bytes, max_chars, max_redirects

    def _request(self, url: str, timeout: float):
        """解析并验证全部地址，再向固定IP发送一跳请求；TLS仍核对原主机。"""
        parts = urlsplit(public_url(url))
        port = parts.port or (443 if parts.scheme == 'https' else 80)
        addresses = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
            raise QueryFault('WEB_URL_BLOCKED', '网页解析到了受限网络地址。')
        connection = http.client.HTTPConnection(parts.hostname, port, timeout=timeout)
        raw = None
        try:
            raw = socket.create_connection((addresses[0][4][0], port), timeout=timeout)
            transport = (ssl.create_default_context().wrap_socket(raw, server_hostname=parts.hostname)
                         if parts.scheme == 'https' else raw)
            connection.sock = transport
            connection.request('GET', urlunsplit(('', '', parts.path or '/', parts.query, '')),
                               headers={'Host': parts.netloc, 'User-Agent': 'VisionScope/0.1', 'Accept-Encoding': 'identity'})
            response = connection.getresponse()
            if response.status in {301, 302, 303, 307, 308}:
                return response.status, response.getheader('Location', ''), '', b''
            if response.status != 200:
                raise QueryFault('WEB_HTTP_ERROR', '网页正文暂不可用。', retryable=response.status >= 500)
            content_type = response.getheader('Content-Type', '')
            if content_type.split(';')[0].strip().lower() not in {'text/html', 'text/plain', 'application/xhtml+xml'}:
                raise QueryFault('WEB_CONTENT_UNSUPPORTED', '网页内容类型不受支持。')
            body, started = bytearray(), monotonic()
            while len(body) <= self.max_bytes:
                remaining = timeout - (monotonic() - started)
                if remaining <= 0:
                    raise TimeoutError()
                transport.settimeout(remaining)
                chunk = response.read(min(65536, self.max_bytes + 1 - len(body)))
                if not chunk:
                    break
                body.extend(chunk)
            if len(body) > self.max_bytes:
                raise QueryFault('WEB_RESPONSE_TOO_LARGE', '网页正文超过大小限制。')
            return 200, '', content_type, bytes(body)
        finally:
            connection.close()
            if raw is not None:
                raw.close()

    def fetch(self, url: str, *, control) -> tuple[str, str, str]:
        """返回最终URL、标题与有界正文；每跳计账，异常交上层保留摘要。"""
        current = public_url(url)
        try:
            for _ in range(self.max_redirects + 1):
                status, location, content_type, body = control.call('fetch', 'web.fetch',
                    lambda: self._request(current, min(15., control.remaining())))
                if status == 200:
                    charset = re.search(r'charset\s*=\s*["\x27]?([\w-]+)', content_type, flags=re.I)
                    if charset is None:
                        charset = re.search(r'charset\s*=\s*["\x27]?([\w-]+)',
                                            body[:2048].decode('ascii', errors='ignore'), flags=re.I)
                    try:
                        text = body.decode(charset.group(1) if charset else 'utf-8', errors='replace')
                    except LookupError:
                        raise QueryFault('WEB_TEXT_ENCODING', '网页字符编码无法识别。') from None
                    if text.count('\ufffd') / max(1, len(text)) > .02:
                        raise QueryFault('WEB_TEXT_ENCODING', '网页正文字符解码不可靠。')
                    if 'html' in content_type:
                        parser = _ArticleParser()
                        parser.feed(text)
                        title, text = ' '.join(parser.title).strip(), ''.join(parser.parts)
                    else:
                        title = ''
                    text = '\n'.join(' '.join(line.split()) for line in text.splitlines() if line.strip())
                    if not text:
                        raise QueryFault('WEB_TEXT_EMPTY', '网页未提取到可用正文。')
                    return current, title, text[:self.max_chars]
                current = public_url(urljoin(current, location))
            raise QueryFault('WEB_REDIRECT_LIMIT', '网页重定向次数超过限制。')
        except (OSError, http.client.HTTPException):
            raise QueryFault('WEB_UNAVAILABLE', '网页抓取失败或超时。', retryable=True) from None
