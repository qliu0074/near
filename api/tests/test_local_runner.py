import importlib.util
from pathlib import Path
import pytest

spec = importlib.util.spec_from_file_location('near_local_runner', Path(__file__).resolve().parents[2] / 'scripts/run-local.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def test_real_provider_reads_private_env_without_forcing_mock(tmp_path):
    env_file = tmp_path / '.env'
    env_file.write_text('AI_PROVIDER=qwen\nQWEN_API_KEY=test-only\nQWEN_BASE_URL=https://example.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1\nQWEN_CHAT_MODEL=qwen-plus\n')
    env = runner.build_environment(tmp_path, environ={}, env_file=env_file)
    assert env['AI_PROVIDER'] == 'qwen'
    assert env['QWEN_API_KEY'] == 'test-only'
    assert env['QWEN_CHAT_MODEL'] == 'qwen-plus'
    assert env['EMAIL_MODE'] == 'development'
    assert env['ELASTICSEARCH_URL'] == ''


def test_tests_and_explicit_demo_do_not_require_or_use_real_provider(tmp_path):
    env_file = tmp_path / '.env'
    env_file.write_text('AI_PROVIDER=qwen\nQWEN_API_KEY=\n')
    assert runner.build_environment(tmp_path, test_mode=True, environ={}, env_file=env_file)['AI_PROVIDER'] == 'mock'
    assert runner.build_environment(tmp_path, provider='mock', environ={}, env_file=env_file)['AI_PROVIDER'] == 'mock'


def test_real_provider_requires_key_and_resolved_endpoint(tmp_path):
    env_file = tmp_path / '.env'
    env_file.write_text('AI_PROVIDER=qwen\n')
    with pytest.raises(ValueError, match='QWEN_API_KEY'):
        runner.build_environment(tmp_path, environ={}, env_file=env_file)
    with pytest.raises(ValueError, match='WorkspaceId'):
        runner.build_environment(tmp_path, environ={'QWEN_API_KEY': 'test-only',
            'QWEN_BASE_URL': 'https://{WorkspaceId}.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1'}, env_file=env_file)


def test_environment_and_explicit_override_take_precedence(tmp_path):
    env_file = tmp_path / '.env'
    env_file.write_text('AI_PROVIDER=qwen\n')
    assert runner.build_environment(tmp_path, environ={'AI_PROVIDER': 'mock'}, env_file=env_file)['AI_PROVIDER'] == 'mock'
    assert runner.build_environment(tmp_path, provider='mock', environ={}, env_file=env_file)['AI_PROVIDER'] == 'mock'


def test_smoke_and_web_drop_private_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, 'dotenv_values', lambda *a, **kw: pytest.fail('Unexpected .env read'))
    private = {'QWEN_API_KEY': 'key', 'RERANK_API_KEY': 'key', 'SMTP_PASSWORD': 'pw',
               'AUTH_SECRET': 'secret', 'OTHER_SECRET': 'private', 'NEXT_PUBLIC_TOKEN': 'private',
               'TOKEN_LIMIT': '1', 'RERANK_ENABLED': 'true', 'QWEN_TOKENIZER_PATH': 'missing'}
    source = dict(private, AI_PROVIDER='qwen', DATABASE_URL='postgresql://private',
                  PATH='local-bin', NEAR_BROWSER_CHANNEL='msedge')
    web = runner.runtime_environment(source)
    smoke = runner.build_environment(tmp_path, test_mode=True, environ=source)
    for env in (web, smoke):
        assert private.keys().isdisjoint(env)
        assert env['PATH'] == 'local-bin'
        assert env['NEAR_BROWSER_CHANNEL'] == 'msedge'
    assert 'DATABASE_URL' not in web and 'AI_PROVIDER' not in web
    assert smoke['NEAR_SKIP_DOTENV'] == '1'
    assert smoke['AI_PROVIDER'] == 'mock'
    assert smoke['DATABASE_URL'] == 'sqlite:///' + (tmp_path / 'near.db').as_posix()


@pytest.mark.parametrize(('setting', 'message'), [
    ({'CONTEXT_SELECTION': 'bad'}, 'CONTEXT_SELECTION'),
    ({'RERANK_ENABLED': 'true'}, 'Rerank'),
    ({'QWEN_TOKENIZER_PATH': 'missing-tokenizer.json'}, 'QWEN_TOKENIZER_PATH'),
    ({'TOKEN_LIMIT': 'sensitive-value'}, 'numeric'),
])
def test_check_config_uses_api_validation_before_startup(monkeypatch, capsys, setting, message):
    monkeypatch.setattr(runner.sys, 'argv', ['run-local.py', '--check-config'])
    monkeypatch.setattr(runner.os, 'environ', runner.runtime_environment())
    monkeypatch.setattr(runner, 'dotenv_values', lambda *a, **kw: dict(setting, AUTH_SECRET='sensitive-value'))
    with pytest.raises(SystemExit) as error:
        runner.main()
    captured = capsys.readouterr()
    assert error.value.code == 2
    assert message in captured.err
    assert 'sensitive-value' not in captured.err + captured.out
    assert 'Configuration valid' not in captured.out


def test_isolated_api_defaults_and_smoke_preflight(tmp_path):
    from app.config import Settings
    settings = Settings()
    assert settings.database_url == 'sqlite:///:memory:'
    assert settings.provider == 'mock' and not settings.qwen_key
    assert not settings.rerank_enabled and not settings.qwen_tokenizer_path
    assert settings.token_limit == 100000
    runner.validate_configuration(runner.build_environment(tmp_path, test_mode=True))
    assert not (tmp_path / 'near.db').exists()


@pytest.mark.parametrize('options', [
    ['--live'], ['--live-qwen', '--load-test'], ['--live-qwen', '--smoke'], ['--live-qwen', '--browser'],
    ['--live-qwen', '--latency'], ['--live-qwen', '--provider', 'mock'],
    ['--load-test', '--provider', 'qwen'], ['--load-rounds', '1'], ['--load-levels', '4'],
])
def test_runner_rejects_mixed_paid_and_mock_modes(monkeypatch, options):
    monkeypatch.setattr(runner.sys, 'argv', ['run-local.py', *options])
    monkeypatch.setattr(runner, 'build_environment', lambda *args: pytest.fail('Unexpected preflight'))
    with pytest.raises(SystemExit) as error:
        runner.main()
    assert error.value.code == 2


def test_live_client_has_no_provider_secret(monkeypatch, tmp_path):
    import argparse
    calls = []
    monkeypatch.setattr(runner.subprocess, 'run', lambda command, **kwargs: calls.append((command, kwargs)))
    env = {'AI_PROVIDER': 'qwen', 'QWEN_API_KEY': 'test-only'}
    runner.run_checks(argparse.Namespace(live_qwen=True), tmp_path, 'node', env, runner.runtime_environment(env))
    [(command, options)] = calls
    assert command[1:] == ['tests/qwen_chat.py', '--live-qwen', str(tmp_path)]
    assert 'QWEN_API_KEY' not in options['env']
    assert options['check'] is True


def test_live_check_isolated_from_normal_database_and_worker(monkeypatch, tmp_path):
    from contextlib import nullcontext
    from unittest.mock import MagicMock

    monkeypatch.setattr(runner.sys, 'argv', ['run-local.py', '--live-qwen'])
    monkeypatch.setattr(runner.os, 'environ', runner.runtime_environment())
    monkeypatch.setattr(runner, 'dotenv_values', lambda *a, **kw: {
        'DATABASE_URL': 'sqlite:///persistent.db', 'AI_PROVIDER': 'mock',
        'QWEN_API_KEY': 'test-only', 'QWEN_BASE_URL': 'https://example.com/compatible-mode/v1',
    })
    monkeypatch.setattr(runner, 'validate_configuration', lambda env: None)
    monkeypatch.setattr(runner.shutil, 'which', lambda _: 'node')
    monkeypatch.setattr(runner.socket, 'socket', MagicMock())
    monkeypatch.setattr(runner.tempfile, 'TemporaryDirectory', lambda **kwargs: nullcontext(str(tmp_path)))
    monkeypatch.setattr(runner, 'ROOT', tmp_path / 'project')
    for name in ('web/node_modules/next/dist/bin/next', 'web/.next/standalone/server.js'):
        target = runner.ROOT / name
        target.parent.mkdir(parents=True)
        target.touch()
    services = []
    def start(command, *, cwd, env):
        services.append(env)
        return MagicMock(**{'poll.return_value': None})
    monkeypatch.setattr(runner.subprocess, 'Popen', start)
    checks = []
    monkeypatch.setattr(runner.subprocess, 'run', lambda command, **kwargs: checks.append(kwargs['env']))
    opener = MagicMock()
    opener.open.return_value.__enter__.return_value.status = 200
    monkeypatch.setattr(runner.urllib.request, 'build_opener', lambda *_: opener)
    runner.main()
    api, worker, web = services
    migration, client = checks
    assert api['AI_PROVIDER'] == 'qwen' and api['QWEN_API_KEY'] == 'test-only'
    for env in (api, migration, worker):
        assert env['DATABASE_URL'] == 'sqlite:///' + (tmp_path / 'near.db').as_posix()
    for env in (worker, web, migration, client):
        assert 'QWEN_API_KEY' not in env
