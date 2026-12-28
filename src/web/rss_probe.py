"""Intentionally NOT a general Internet fetcher: numeric local RSSHub only."""
import asyncio
import time
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

import aiohttp

from .source_service import EditError

AVAILABLE_ORIGINS = frozenset({'http://127.0.0.1:1200', 'http://127.0.0.1:1201'})
MAX_BYTES = 2 * 1024 * 1024


def check_url(url, origins):
    try:
        parsed = urlsplit(url)
        origin = f'{parsed.scheme}://{parsed.netloc}'
        if (not isinstance(url, str) or any(ord(c) < 33 for c in url)
                or parsed.scheme != 'http' or parsed.hostname != '127.0.0.1'
                or parsed.username or parsed.password or parsed.query or parsed.fragment
                or origin not in origins or origin not in AVAILABLE_ORIGINS):
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise EditError(422, '仅支持启动参数精确允许的本地 RSSHub 地址（无凭证/查询参数）；其他来源只配置，不进行网络测试') from None
    return url


async def fetch_local(url):
    # Numeric address: no DNS / rebinding. No redirects, proxies, cookies,
    # compressed bodies, authorization, enclosures or article requests.
    timeout = aiohttp.ClientTimeout(total=10, connect=3, sock_read=5)
    async with aiohttp.ClientSession(timeout=timeout, trust_env=False, cookie_jar=aiohttp.DummyCookieJar(), auto_decompress=False) as session:
        async with session.get(url, allow_redirects=False, headers={'Accept-Encoding': 'identity', 'Accept': 'application/rss+xml, application/atom+xml, application/xml'}) as response:
            if response.status != 200:
                raise EditError(422, f'RSSHub HTTP 状态 {response.status}；不跟随重定向')
            if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
                raise EditError(422, '为限制响应大小，不接受压缩 feed')
            body = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                body.extend(chunk)
                if len(body) > MAX_BYTES:
                    raise EditError(422, 'Feed 响应超过 2 MiB 上限')
            return bytes(body)


async def probe(url, origins):
    check_url(url, origins)
    start = time.monotonic()
    try:
        body = await asyncio.wait_for(fetch_local(url), timeout=11)
        if len(body) > MAX_BYTES:
            raise EditError(422, 'Feed 响应超过 2 MiB 上限')
        # Do not accept DTD/entity expansion, and never return feed content.
        declarations = body.replace(b'\x00', b'').upper()
        if b'<!DOCTYPE' in declarations or b'<!ENTITY' in declarations:
            raise EditError(422, '不支持带 DTD 或实体声明的 feed')
        root = ET.fromstring(body)
        tag = root.tag.rsplit('}', 1)[-1]
        if tag not in ('rss', 'feed', 'RDF'):
            raise EditError(422, 'HTTP 可达，但响应不是 RSS/Atom feed')
        count = sum(node.tag.rsplit('}', 1)[-1] in ('item', 'entry') for node in root.iter())
    except (aiohttp.ClientError, asyncio.TimeoutError):
        raise EditError(422, 'RSSHub 连接失败或超时（总预算 11 秒）') from None
    except ET.ParseError:
        raise EditError(422, '响应 XML 无法解析为 feed') from None
    return {'status': 'ok', 'entries': count, 'elapsed_ms': round((time.monotonic() - start) * 1000), 'message': 'Feed 下载及 RSS/Atom 结构检查完成；未提取正文、未检查时间窗口、未评分或保存'}
