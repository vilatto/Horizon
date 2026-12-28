"""Trusted-LAN source editor, no pipeline or publication endpoints."""
import argparse
import asyncio
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

from .source_service import EditError, SourceService

STATIC = Path(__file__).parent / 'static'


def create_app(service, *, allowed_hosts, rss_origins=()):
    token = secrets.token_urlsafe(32)
    from .rss_probe import AVAILABLE_ORIGINS, probe
    origins = frozenset(rss_origins)
    if not origins <= AVAILABLE_ORIGINS:
        raise ValueError('仅允许精确配置本地 RSSHub :1200 / :1201 origin')
    probe_lock = asyncio.Lock()
    hosts = frozenset(allowed_hosts)

    @web.middleware
    async def security(request, handler):
        try:
            try:
                parsed = urlsplit('http://' + request.host)
                host = parsed.hostname
                if parsed.username or parsed.password or parsed.path or host not in hosts:
                    raise EditError(403, 'Host 不允许')
            except ValueError:
                raise EditError(403, 'Host 不允许') from None
            origin = request.headers.get('Origin')
            expected = f'{request.scheme}://{request.host}'
            if origin is not None and origin != expected:
                raise EditError(403, '仅允许同源请求')
            if request.headers.get('Sec-Fetch-Site') == 'cross-site':
                raise EditError(403, '仅允许同源请求')
            if request.method not in ('GET', 'HEAD'):
                if not origin or request.content_type != 'application/json' or not secrets.compare_digest(request.headers.get('X-CSRF-Token', ''), token):
                    raise EditError(403, '需要同源 JSON 与 CSRF token')
            response = await handler(request)
        except EditError as exc:
            response = web.json_response({'error': exc.message}, status=exc.status)
        except web.HTTPException as exc:
            response = web.json_response({'error': '请求不存在或不允许'}, status=exc.status)
        except (ValueError, TypeError, KeyError):
            response = web.json_response({'error': '请求或配置格式不正确；原文件未修改'}, status=422)
        except Exception:
            # Deliberately exclude exception text, URLs, input and paths.
            response = web.json_response({'error': '操作失败；请在服务端检查文件权限或配置，不要上传凭据'}, status=500)
        response.headers.update({
            'Cache-Control': 'no-store',
            'X-Content-Type-Options': 'nosniff',
            'Referrer-Policy': 'no-referrer',
            'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        })
        return response

    app = web.Application(middlewares=[security], client_max_size=256 * 1024)

    async def view(request):
        result = await asyncio.to_thread(service.view)
        result['csrf_token'] = token
        return web.json_response(result)

    async def change(request):
        payload = await request.json()
        method = service.save if request.method == 'PUT' else service.validate
        result = await asyncio.to_thread(method, payload)
        result['csrf_token'] = token
        return web.json_response(result)

    async def test_feed(request):
        payload = await request.json()
        if not isinstance(payload, dict) or set(payload) - {'base_revision', 'url', 'index'}:
            raise EditError(422, '测试请求格式不正确')
        raw, revision = await asyncio.to_thread(service.read)
        if payload.get('base_revision') != revision:
            raise EditError(409, '配置已修改，请重新加载后测试')
        url = payload.get('url')
        if url is None:
            index = payload.get('index')
            feeds = raw.get('sources', {}).get('rss', [])
            if type(index) is not int or not 0 <= index < len(feeds):
                raise EditError(422, '请选择一个 RSS 草稿或已有 feed')
            url = feeds[index]['url']
        if probe_lock.locked():
            raise EditError(429, '已有测试正在执行，请稍后重试')
        async with probe_lock:
            return web.json_response(await probe(url, origins))

    async def asset(request):
        name = request.match_info.get('name', 'index.html')
        if name not in ('index.html', 'app.js', 'style.css'):
            raise web.HTTPNotFound()
        return web.Response(body=(STATIC / name).read_bytes(), content_type={'index.html': 'text/html', 'app.js': 'text/javascript', 'style.css': 'text/css'}[name], charset='utf-8')

    app.router.add_get('/api/sources', view)
    app.router.add_put('/api/sources', change)
    app.router.add_post('/api/sources/validate', change)
    app.router.add_post('/api/sources/test', test_feed)
    app.router.add_get('/', asset)
    app.router.add_get('/static/{name}', asset)
    return app


def main():
    parser = argparse.ArgumentParser(description='Horizon 本地信源管理（仅可信网络，不提供登录）')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8088)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--allow-rss-origin', action='append', default=[])
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    config = args.config if args.config.is_absolute() else workspace / args.config
    allowed_hosts = {args.host, 'localhost', '127.0.0.1', '::1'} - {'0.0.0.0', '::'}
    if args.host in ('0.0.0.0', '::'):
        parser.error('请绑定明确的 loopback 或可信 LAN 地址，不接受通配地址')
    app = create_app(SourceService(workspace, config), allowed_hosts=allowed_hosts, rss_origins=args.allow_rss_origin)
    web.run_app(app, host=args.host, port=args.port, access_log=None)


if __name__ == '__main__':
    main()
