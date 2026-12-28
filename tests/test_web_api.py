import asyncio
import json

from aiohttp.test_utils import TestClient, TestServer

from test_web_sources import store


def test_http_security_and_save(store):
    async def scenario():
        from src.web.server import create_app
        async with TestClient(TestServer(create_app(store, allowed_hosts={'127.0.0.1'}))) as client:
            response = await client.get('/api/sources')
            assert response.status == 200
            assert response.headers['Cache-Control'] == 'no-store'
            view = await response.json()
            assert view['csrf_token']
            assert 'private-token' not in json.dumps(view)
            payload = {'base_revision': view['revision'], 'operations': [{'action': 'update', 'target': 'rss', 'index': 0, 'fields': {'name': 'Web'}}]}
            assert (await client.put('/api/sources', json=payload)).status == 403
            headers = {'X-CSRF-Token': view['csrf_token'], 'Origin': str(client.make_url('/')).rstrip('/')}
            assert (await client.put('/api/sources', json=payload, headers={**headers, 'Origin': 'https://evil.example'})).status == 403
            assert (await client.get('/api/sources', headers={'Host': 'evil.example'})).status == 403
            before = store.path.read_bytes()
            assert (await client.post('/api/sources/validate', json=payload, headers=headers)).status == 200
            assert store.path.read_bytes() == before
            assert (await client.put('/api/sources', json=payload, headers=headers)).status == 200
            assert store.read()[0]['sources']['rss'][0]['name'] == 'Web'
            assert (await client.put('/api/sources', json=payload, headers=headers)).status == 409
            for path in ['/.env', '/data/config.json', '/static/../source_service.py']:
                assert (await client.get(path)).status == 404
    asyncio.run(scenario())


def test_rss_test_is_restricted_and_never_writes(store, monkeypatch):
    async def scenario():
        from src.web.server import create_app
        from src.web import rss_probe
        calls = []
        async def fetch(url):
            calls.append(url)
            return b'<?xml version="1.0"?><rss version="2.0"><channel><item><title>x</title><enclosure url="https://must-not-fetch.example/audio.mp3"/></item></channel></rss>'
        monkeypatch.setattr(rss_probe, 'fetch_local', fetch)
        async with TestClient(TestServer(create_app(store, allowed_hosts={'127.0.0.1'}, rss_origins=['http://127.0.0.1:1200']))) as client:
            view = await (await client.get('/api/sources')).json()
            headers = {'X-CSRF-Token': view['csrf_token'], 'Origin': str(client.make_url('/')).rstrip('/')}
            before = store.path.read_bytes()
            for url in ['https://example.com/feed', 'http://127.0.0.1:1201/feed', 'http://localhost:1200/feed', 'http://127.0.0.1:1200@evil.example/feed', 'file:///etc/passwd', 'http://169.254.169.254/latest', 'http://127.0.0.1:1200/feed?token=secret']:
                response = await client.post('/api/sources/test', json={'base_revision': view['revision'], 'url': url}, headers=headers)
                assert response.status == 422
                assert url not in await response.text()
            assert calls == []
            response = await client.post('/api/sources/test', json={'base_revision': view['revision'], 'url': 'http://127.0.0.1:1200/feed'}, headers=headers)
            assert response.status == 200
            assert (await response.json())['entries'] == 1
            assert calls == ['http://127.0.0.1:1200/feed']
            assert store.path.read_bytes() == before
            assert not store.path.with_name('config.json.web-ui.bak').exists()
    asyncio.run(scenario())


def test_static_editor_available(store):
    async def scenario():
        from src.web.server import create_app
        async with TestClient(TestServer(create_app(store, allowed_hosts={'127.0.0.1'}))) as client:
            page = await client.get('/')
            assert page.status == 200
            html = await page.text()
            assert '信源管理' in html and '/static/app.js' in html
            script = await client.get('/static/app.js')
            assert script.status == 200
            assert 'localStorage' not in await script.text()
            view = await (await client.get('/api/sources')).json()
            assert 'rss' in view['schemas']
            assert view['profiles'][0]['name']
    asyncio.run(scenario())


def test_errors_are_redacted_and_test_concurrency_is_bounded(store, monkeypatch):
    async def scenario():
        from src.web.server import create_app
        from src.web import rss_probe
        entered, release = asyncio.Event(), asyncio.Event()
        async def slow(url):
            entered.set()
            await release.wait()
            return b'<rss><channel/></rss>'
        monkeypatch.setattr(rss_probe, 'fetch_local', slow)
        async with TestClient(TestServer(create_app(store, allowed_hosts={'127.0.0.1'}, rss_origins=['http://127.0.0.1:1200']))) as client:
            view = await (await client.get('/api/sources')).json()
            headers = {'X-CSRF-Token': view['csrf_token'], 'Origin': str(client.make_url('/')).rstrip('/')}
            payload = {'base_revision': view['revision'], 'url': 'http://127.0.0.1:1200/feed'}
            first = asyncio.create_task(client.post('/api/sources/test', json=payload, headers=headers))
            await entered.wait()
            assert (await client.post('/api/sources/test', json=payload, headers=headers)).status == 429
            release.set()
            assert (await first).status == 200
            def fail(payload):
                raise OSError('private-token and secret/file/path')
            monkeypatch.setattr(store, 'save', fail)
            response = await client.put('/api/sources', json={'base_revision': view['revision'], 'operations': []}, headers=headers)
            assert response.status == 500
            assert 'private-token' not in await response.text()
            response = await client.put('/api/sources', data='{}', headers={'Origin': headers['Origin'], 'X-CSRF-Token': view['csrf_token'], 'Content-Type': 'text/plain'})
            assert response.status == 403
            response = await client.get('/api/sources', headers={'Sec-Fetch-Site': 'cross-site'})
            assert response.status == 403
    asyncio.run(scenario())
