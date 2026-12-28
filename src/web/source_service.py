"""Lossless, whitelist-only source editor. Never serialize runtime configuration."""
import copy
import hashlib
import json
import os
import re
import stat
import tempfile
from datetime import datetime, timezone
from filelock import FileLock
from urllib.parse import urlsplit
from pathlib import Path

from src.models import Config
from src.processing.profiles import ProfileRegistry

COMMON = ['enabled', 'category', 'profile']
SCHEMAS = {
    'rss': ['name', 'url', *COMMON, 'content_extractor'],
    'github': ['type', 'username', 'owner', 'repo', 'since', 'language', 'spoken_language', *COMMON],
    'reddit.subreddits': ['subreddit', 'sort', 'time_filter', 'fetch_limit', 'min_score', *COMMON],
    'reddit.users': ['username', 'sort', 'fetch_limit', *COMMON],
    'telegram.channels': ['channel', 'fetch_limit', *COMMON],
}
GROUPS = {
    'hackernews': [*COMMON, 'fetch_top_stories', 'min_score'],
    'twitter': [*COMMON, 'users', 'keywords'],
    'reddit': ['enabled'], 'telegram': ['enabled'],
    'bluesky': ['enabled'], 'openbb': ['enabled'], 'ossinsight': ['enabled'],
    'gdelt': ['enabled'], 'google_news': ['enabled'],
}


class EditError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message
        super().__init__(message)


class SourceService:
    def __init__(self, workspace, config):
        self.workspace = Path(workspace).resolve()
        self.path = Path(config).resolve()

    def read(self):
        data = self.path.read_bytes()
        return json.loads(data), hashlib.sha256(data).hexdigest()

    def registry(self, raw):
        def expand(value, active=True):
            if isinstance(value, dict):
                active = active and value.get('enabled') is not False
                return {k: expand(v, active) for k, v in value.items()}
            if isinstance(value, list):
                return [expand(v, active) for v in value]
            if isinstance(value, str):
                def env(match):
                    if match[1] not in os.environ:
                        if not active:
                            return match[0]
                        raise EditError(422, '配置引用的环境变量尚未设置；请在服务端配置后重试')
                    return os.environ[match[1]]
                return re.sub(r'\$\{([A-Za-z_][A-Za-z0-9_]*)\}', env, value)
            return value
        try:
            # Delivery and AI secrets need not be present in the editor's environment.
            expanded = {k: expand(v, active=k == 'sources') for k, v in raw.items()}
            return ProfileRegistry.from_config(Config.model_validate(expanded), base_dir=self.workspace)
        except (ValueError, OSError):
            raise EditError(422, '配置或 profile 校验失败；请检查字段类型、必填项及候选 profile，原文件未修改') from None

    def candidate(self, raw, revision, payload):
        if not isinstance(payload, dict) or set(payload) != {'base_revision', 'operations'}:
            raise EditError(422, '请求格式不正确')
        if payload['base_revision'] != revision:
            raise EditError(409, '配置已被修改；草稿已保留，请重新加载后人工合并')
        operations = payload['operations']
        if not isinstance(operations, list) or len(operations) > 1000:
            raise EditError(422, '操作列表不正确或过大')
        self.registry(raw)
        result = copy.deepcopy(raw)
        sources = result.setdefault('sources', {})
        for op in operations:
            if not isinstance(op, dict) or set(op) - {'action', 'target', 'index', 'fields', 'value'}:
                raise EditError(422, '操作格式不正确')
            target, action = op.get('target'), op.get('action')
            string_list = target in ('twitter.users', 'twitter.keywords')
            if target not in SCHEMAS and target not in GROUPS and not string_list:
                raise EditError(422, '不允许修改此配置区域')
            parts = target.split('.')
            if parts[0] in ('twitter', 'openbb', 'gdelt', 'google_news') and sources.get(parts[0]) is None:
                sources[parts[0]] = {'enabled': False}
            if target in GROUPS:
                if action != 'update':
                    raise EditError(422, '单例来源只支持编辑；停用请使用开关')
                obj = sources.setdefault(target, {})
                if obj is None:
                    obj = sources[target] = {}
            else:
                parent = sources if len(parts) == 1 else sources.setdefault(parts[0], {})
                if parent is None:
                    parent = sources[parts[0]] = {}
                values = parent.setdefault(parts[-1], [])
                if action not in ('add', 'update', 'delete'):
                    raise EditError(422, '不支持的操作')
                index = op.get('index')
                if action != 'add' and (type(index) is not int or not 0 <= index < len(values)):
                    raise EditError(422, '行标识无效')
                if action == 'delete':
                    values.pop(index)
                    continue
                if string_list:
                    value = op.get('value')
                    if not isinstance(value, str) or not value.strip() or len(value) > 1000:
                        raise EditError(422, 'X 目标必须是非空字符串')
                    if action == 'add':
                        values.append(value)
                    else:
                        values[index] = value
                    continue
                obj = {} if action == 'add' else values[index]
                if action == 'add':
                    values.append(obj)
            fields = op.get('fields')
            allowed = GROUPS.get(target, SCHEMAS.get(target, []))
            if not isinstance(fields, dict) or set(fields) - set(allowed):
                raise EditError(422, '含不允许编辑的字段')
            for key, value in fields.items():
                if key == 'enabled' and type(value) is not bool:
                    raise EditError(422, '开关必须为布尔值')
                if key in ('users', 'keywords') and (not isinstance(value, list) or any(not isinstance(v, str) for v in value)):
                    raise EditError(422, 'X 目标必须为字符串列表')
                if key == 'url':
                    if not isinstance(value, str):
                        raise EditError(422, 'RSS 地址不正确')
                    if not re.fullmatch(r'\$\{[A-Za-z_][A-Za-z0-9_]*\}', value):
                        parsed = urlsplit(value)
                        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                            raise EditError(422, '仅接受无凭证、无查询参数的 HTTP(S) 地址；私有地址请在服务端配置环境引用')
                obj[key] = value
            if target == 'github':
                kind = obj.get('type')
                required = {'user_events': ['username'], 'repo_releases': ['owner', 'repo'], 'trending': []}
                if kind not in required or any(not isinstance(obj.get(k), str) or not obj[k].strip() for k in required.get(kind, [])):
                    raise EditError(422, 'GitHub 类型或目标缺失：用户事件需用户名，仓库发布需 owner/repo')
        self.registry(result)
        return result

    def validate(self, payload):
        raw, revision = self.read()
        result = self.candidate(raw, revision, payload)
        return self.project(result, revision)

    def save(self, payload):
        with FileLock(str(self.path) + '.web-ui.lock', timeout=5):
            raw, revision = self.read()
            candidate = self.candidate(raw, revision, payload)
            content = (json.dumps(candidate, ensure_ascii=False, indent=2) + '\n').encode()
            # Projection/profile loading must succeed before changing the file.
            expected = hashlib.sha256(content).hexdigest()
            response = self.project(candidate, expected)
            backup = self.path.with_name(self.path.name + '.web-ui.bak')
            if not backup.exists():
                fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(self.path.read_bytes())
                    stream.flush()
                    os.fsync(stream.fileno())
            mode = stat.S_IMODE(self.path.stat().st_mode)
            fd, temporary = tempfile.mkstemp(prefix='.web-ui-', dir=self.path.parent)
            try:
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                    os.fchmod(stream.fileno(), mode)
                if self.read()[1] != revision:
                    raise EditError(409, '配置已被其他程序修改；未保存')
                os.replace(temporary, self.path)
                if self.path.read_bytes() != content:
                    raise EditError(500, '保存后读回不一致；请检查文件')
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
            response['saved_at'] = datetime.now(timezone.utc).isoformat()
            return response

    def view(self):
        raw, revision = self.read()
        return self.project(raw, revision)

    def project(self, raw, revision):
        registry = self.registry(raw)
        sources = raw.get('sources', {})
        groups = {}
        defaults = {'hackernews': True, 'reddit': True, 'telegram': True, 'twitter': True, 'openbb': True}
        optional = {'twitter', 'openbb', 'gdelt', 'google_news'}
        for key, fields in GROUPS.items():
            group = sources.get(key) or {}
            safe = {k: group[k] for k in fields if k in group}
            safe.setdefault('enabled', False if key in optional and sources.get(key) is None else defaults.get(key, False))
            groups[key] = {'fields': safe, 'editable': fields, 'rows': [], 'readonly': key not in ('hackernews', 'twitter', 'reddit', 'telegram')}
        for target, fields in SCHEMAS.items():
            parts = target.split('.')
            group = groups.setdefault(parts[0], {'fields': {}, 'editable': [], 'rows': [], 'readonly': False})
            values = sources.get(parts[0], []) if len(parts) == 1 else (sources.get(parts[0]) or {}).get(parts[1], [])
            for index, value in enumerate(values):
                safe = {k: value[k] for k in fields if k in value and k != 'url'}
                group['rows'].append({'id': f'{target}:{index}', 'target': target, 'fields': safe, 'editable': fields, 'url_configured': bool(value.get('url')), 'url_note': '地址已配置（不回显；留空保留）' if value.get('url') else ''})
        return {'revision': revision, 'groups': groups, 'profiles': [{'id': p.id, 'name': p.definition.display_names.get('zh', p.definition.name)} for p in registry.profiles], 'schemas': SCHEMAS, 'extractors': sorted({'trafilatura', 'firecrawl', 'outcrawl', 'specstream'} | set(raw.get('extractors', {}))), 'rss_test': '仅支持启动参数精确允许的本地 RSSHub；其他地址只配置、不联网测试'}
