import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from src.web import rss_probe
from src.web.source_service import EditError


@pytest.mark.parametrize('body', [b'<html>not feed</html>', b'<rss>', b'<!DOCTYPE rss [<!ENTITY x "hi">]><rss>&x;</rss>', '<!DOCTYPE rss [<!ENTITY x "hi">]><rss>&x;</rss>'.encode('utf-16')])
def test_bad_feeds_are_rejected(body, monkeypatch):
    async def fetch(url):
        return body
    monkeypatch.setattr(rss_probe, 'fetch_local', fetch)
    async def scenario():
        with pytest.raises(EditError):
            await rss_probe.probe('http://127.0.0.1:1200/feed', rss_probe.AVAILABLE_ORIGINS)
    asyncio.run(scenario())


def test_local_transport_never_redirects_or_accepts_large_compressed_bodies():
    async def scenario():
        calls = []
        async def handler(request):
            calls.append(request.path)
            if request.path == '/redirect':
                return web.Response(status=302, headers={'Location': '/secret'})
            if request.path == '/compressed':
                return web.Response(body=b'not-really-gzip', headers={'Content-Encoding': 'gzip'})
            if request.path == '/big':
                return web.Response(body=b'x' * (rss_probe.MAX_BYTES+1))
            return web.Response(body=b'<rss><channel/></rss>')
        app = web.Application()
        app.router.add_get('/{path}', handler)
        async with TestServer(app) as server:
            for path in ['redirect', 'compressed', 'big']:
                with pytest.raises(EditError):
                    await rss_probe.fetch_local(str(server.make_url('/'+path)))
            assert '/secret' not in calls
            assert await rss_probe.fetch_local(str(server.make_url('/valid'))) == b'<rss><channel/></rss>'
    asyncio.run(scenario())


def test_timeout_and_empty_atom(monkeypatch):
    async def scenario():
        async def timeout(url):
            raise asyncio.TimeoutError('secret-url')
        monkeypatch.setattr(rss_probe, 'fetch_local', timeout)
        with pytest.raises(EditError) as caught:
            await rss_probe.probe('http://127.0.0.1:1200/feed', rss_probe.AVAILABLE_ORIGINS)
        assert 'secret-url' not in str(caught.value)
        async def empty(url):
            return b'<feed xmlns="http://www.w3.org/2005/Atom"/>'
        monkeypatch.setattr(rss_probe, 'fetch_local', empty)
        assert (await rss_probe.probe('http://127.0.0.1:1200/feed', rss_probe.AVAILABLE_ORIGINS))['entries'] == 0
    asyncio.run(scenario())
