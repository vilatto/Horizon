import json
from pathlib import Path

import pytest


@pytest.fixture
def store(tmp_path):
    from src.web.source_service import SourceService
    raw = {
        'ai': {'provider': 'openai', 'model': 'test', 'api_key_env': 'TEST_KEY', 'extra_body': {'keep': 1}},
        'processing': {'profiles_dir': str(Path(__file__).resolve().parents[1] / 'profiles')},
        'sources': {'rss': [{'name': 'Private', 'url': 'https://secret.example/private-token', 'enabled': True, 'future': {'keep': 2}}], 'telegram': {'enabled': False, 'channels': []}},
    }
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(raw))
    return SourceService(tmp_path, path)


def test_safe_read_view(store):
    view = store.view()
    assert view['revision']
    assert 'private-token' not in json.dumps(view)
    assert 'extra_body' not in json.dumps(view)
    assert view['groups']['rss']['rows'][0]['fields']['name'] == 'Private'
    assert view['profiles']
    assert view['groups']['telegram']['fields']['enabled'] is False
    assert view['groups']['hackernews']['fields']['enabled'] is True
    assert view['groups']['bluesky']['fields']['enabled'] is False
    assert view['groups']['twitter']['fields']['enabled'] is False
    assert 'trafilatura' in view['extractors']


def test_transaction_preserves_raw_and_conflicts(store):
    from src.web.source_service import EditError
    import os
    before, rev = store.read()
    os.chmod(store.path, 0o640)
    payload = {'base_revision': rev, 'operations': [
        {'action': 'update', 'target': 'rss', 'index': 0, 'fields': {'name': 'Edited', 'profile': ['tech-news', 'tech-blog']}},
        {'action': 'add', 'target': 'twitter.users', 'value': 'example'},
        {'action': 'update', 'target': 'hackernews', 'fields': {'enabled': False}},
    ]}
    store.save(payload)
    after, new_rev = store.read()
    assert after['ai'] == before['ai']
    assert after['processing'] == before['processing']
    assert after['sources']['rss'][0]['url'] == before['sources']['rss'][0]['url']
    assert after['sources']['rss'][0]['future'] == {'keep': 2}
    assert after['sources']['telegram']['enabled'] is False
    assert after['sources']['twitter']['users'] == ['example']
    assert new_rev != rev
    assert store.path.stat().st_mode & 0o777 == 0o640
    backup = store.path.with_name('config.json.web-ui.bak')
    assert json.loads(backup.read_bytes()) == before
    assert backup.stat().st_mode & 0o777 == 0o600
    assert not store.path.with_name('config.json.bak').exists()
    with pytest.raises(EditError) as err:
        store.save(payload)
    assert err.value.status == 409


def test_rejects_forbidden_and_invalid_without_writes(store):
    from src.web.source_service import EditError
    before = store.path.read_bytes()
    for op in [
        {'action': 'update', 'target': 'ai', 'fields': {'model': 'bad'}},
        {'action': 'update', 'target': 'rss', 'index': 0, 'fields': {'future': 4}},
        {'action': 'update', 'target': 'rss', 'index': 0, 'fields': {'profile': ['unknown']}},
        {'action': 'update', 'target': 'rss', 'index': -1, 'fields': {'name': 'bad'}},
        {'action': 'add', 'target': 'twitter.users', 'value': {'enabled': True}},
    ]:
        with pytest.raises(EditError):
            store.save({'base_revision': store.view()['revision'], 'operations': [op]})
        assert store.path.read_bytes() == before


def test_env_refs_and_unknowns_survive_validate_and_crud(store, monkeypatch):
    raw, _ = store.read()
    raw['ai']['base_url'] = '${WEB_TEST_QWEN}'
    raw['sources']['rss'][0]['url'] = '${WEB_TEST_FEED}'
    raw['digest'] = {'default_group': 'untouched'}
    raw['sources']['twitter'] = {'enabled': False, 'users': ['first', 'second'], 'cookie_dir': 'do-not-expose-secret', 'future': {'v': 1}}
    store.path.write_text(json.dumps(raw))
    monkeypatch.setenv('WEB_TEST_QWEN', 'http://127.0.0.1:8888/v1')
    monkeypatch.setenv('WEB_TEST_FEED', 'https://hidden.example/feed-secret')
    view = store.view()
    text = json.dumps(view)
    assert 'feed-secret' not in text and 'do-not-expose-secret' not in text and '8888' not in text
    payload = {'base_revision': view['revision'], 'operations': [
        {'action': 'add', 'target': 'rss', 'fields': {'name': 'New', 'url': 'https://example.org/rss', 'content_extractor': None}},
        {'action': 'update', 'target': 'twitter.users', 'index': 1, 'value': 'third'},
        {'action': 'delete', 'target': 'twitter.users', 'index': 0},
        {'action': 'add', 'target': 'reddit.subreddits', 'fields': {'subreddit': 'python', 'profile': 'tech-news'}},
        {'action': 'add', 'target': 'github', 'fields': {'type': 'repo_releases', 'owner': 'example', 'repo': 'project'}},
    ]}
    original_bytes = store.path.read_bytes()
    store.validate(payload)
    assert store.path.read_bytes() == original_bytes
    store.save(payload)
    after, _ = store.read()
    assert after['ai'] == raw['ai']
    assert after['digest'] == raw['digest']
    assert after['sources']['rss'][0] == raw['sources']['rss'][0]
    assert after['sources']['twitter']['users'] == ['third']
    assert after['sources']['twitter']['future'] == {'v': 1}
    assert after['sources']['twitter']['enabled'] is False


def test_atomic_failure_leaves_config_and_original_backup(store, monkeypatch):
    from src.web import source_service
    before = store.path.read_bytes()
    unrelated_backup = store.path.with_name('config.json.bak')
    unrelated_backup.write_bytes(b'original-wizard-backup')
    def fail(*args):
        raise OSError('private-token-must-never-reach-api')
    monkeypatch.setattr(source_service.os, 'replace', fail)
    with pytest.raises(OSError):
        store.save({'base_revision': store.view()['revision'], 'operations': []})
    assert store.path.read_bytes() == before
    assert unrelated_backup.read_bytes() == b'original-wizard-backup'
    assert list(store.path.parent.glob('.web-ui-*')) == []


def test_concurrent_saves_have_one_winner(store):
    from concurrent.futures import ThreadPoolExecutor
    from src.web.source_service import EditError
    revision = store.view()['revision']
    def save(name):
        try:
            store.save({'base_revision': revision, 'operations': [{'action': 'update', 'target': 'rss', 'index': 0, 'fields': {'name': name}}]})
            return 200
        except EditError as exc:
            return exc.status
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(save, ['one', 'two'])) == [200, 409]


def test_noop_preserves_absent_defaults_and_first_backup(store):
    before, rev = store.read()
    first = store.save({'base_revision': rev, 'operations': []})
    backup = store.path.with_name('config.json.web-ui.bak').read_bytes()
    assert store.read()[0] == before
    assert 'hackernews' not in store.read()[0]['sources']
    store.save({'base_revision': first['revision'], 'operations': [{'action': 'update', 'target': 'rss', 'index': 0, 'fields': {'enabled': False}}]})
    assert store.path.with_name('config.json.web-ui.bak').read_bytes() == backup


def test_new_github_requires_usable_target(store):
    from src.web.source_service import EditError
    with pytest.raises(EditError):
        store.save({'base_revision': store.view()['revision'], 'operations': [{'action': 'add', 'target': 'github', 'fields': {'type': 'repo_releases'}}]})


def test_creating_x_does_not_implicitly_enable_it(store):
    view = store.view()
    assert view['groups']['twitter']['fields']['enabled'] is False
    result = store.save({'base_revision': view['revision'], 'operations': [{'action': 'add', 'target': 'twitter.users', 'value': 'example'}]})
    assert result['groups']['twitter']['fields']['enabled'] is False


def test_disabled_source_missing_env_does_not_block_other_edits(store, monkeypatch):
    from src.web.source_service import EditError
    monkeypatch.delenv('WEB_DISABLED_FEED_KEY', raising=False)
    raw, _ = store.read()
    raw['sources']['rss'].append({
        'name': 'Disabled subscription',
        'url': 'https://example.org/feed?key=${WEB_DISABLED_FEED_KEY}',
        'enabled': False,
    })
    store.path.write_text(json.dumps(raw))
    view = store.view()
    assert len(view['groups']['rss']['rows']) == 2
    store.save({'base_revision': view['revision'], 'operations': [
        {'action': 'update', 'target': 'rss', 'index': 0, 'fields': {'name': 'Still editable'}},
    ]})
    current, revision = store.read()
    assert current['sources']['rss'][1] == raw['sources']['rss'][1]
    before = store.path.read_bytes()
    with pytest.raises(EditError) as error:
        store.save({'base_revision': revision, 'operations': [
            {'action': 'update', 'target': 'rss', 'index': 1, 'fields': {'enabled': True}},
        ]})
    assert error.value.status == 422
    assert store.path.read_bytes() == before


def test_missing_delivery_secret_does_not_block_source_edits(store, monkeypatch):
    raw, _ = store.read()
    monkeypatch.delenv('WEB_DELIVERY_TOKEN', raising=False)
    raw['webhook'] = {'enabled': True, 'url_env': 'X', 'headers': 'Authorization: Bearer ${WEB_DELIVERY_TOKEN}'}
    store.path.write_text(json.dumps(raw))
    assert store.view()['groups']
