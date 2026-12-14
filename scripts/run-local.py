"""Run Near locally, isolated mock checks, or an explicit paid Qwen chat check."""
import argparse
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from urllib.parse import urlsplit
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]


def runtime_environment(environ=None):
    """Pass only OS and browser-launch settings to builds, Web and test processes."""
    keep = {
        'PATH', 'HOME', 'USER', 'TMP', 'TMPDIR', 'TEMP', 'LANG', 'TZ', 'CI',
        'SYSTEMROOT', 'WINDIR', 'PATHEXT', 'COMSPEC', 'SYSTEMDRIVE', 'USERPROFILE',
        'APPDATA', 'LOCALAPPDATA', 'PROGRAMDATA', 'PROGRAMFILES', 'PROGRAMFILES(X86)',
        'XDG_CACHE_HOME', 'XDG_RUNTIME_DIR', 'PLAYWRIGHT_BROWSERS_PATH',
        'NEAR_BROWSER_CHANNEL', 'CODEX_PRIMARY_RUNTIME_NODE_MODULES',
    }
    source = os.environ if environ is None else environ
    env = {k: v for k, v in source.items() if k.upper() in keep or k.startswith('LC_')}
    env.update({'API_INTERNAL_URL': 'http://127.0.0.1:8000', 'PORT': '3000',
                'NEXT_TELEMETRY_DISABLED': '1', 'PYTHONIOENCODING': 'utf-8'})
    return env


def build_environment(data, provider=None, test_mode=False, environ=None, env_file=None):
    if test_mode:
        env = runtime_environment(environ)
    else:
        config = dotenv_values(env_file or ROOT / '.env', encoding='utf-8-sig', interpolate=False)
        env = {key: value for key, value in config.items() if value is not None}
        env.update(os.environ if environ is None else environ)
    selected = 'mock' if test_mode else provider or env.get('AI_PROVIDER', 'mock')
    if selected not in {'mock', 'qwen'}:
        raise ValueError('AI_PROVIDER must be mock or qwen.')
    env.update({'APP_ENV': 'development', 'AI_PROVIDER': selected,
                'EMAIL_MODE': 'development', 'AUTO_SCHEMA': 'false',
                'DATABASE_URL': 'sqlite:///' + (data / 'near.db').as_posix(),
                'ELASTICSEARCH_URL': '', 'WEB_ORIGIN': 'http://localhost:3000',
                'NEAR_SKIP_DOTENV': '1', 'PYTHONIOENCODING': 'utf-8'})
    if selected == 'qwen':
        if not env.get('QWEN_API_KEY', '').strip():
            raise ValueError('Set QWEN_API_KEY in the local .env file before starting Qwen. Do not share the key in chat.')
        endpoint = env.get('QWEN_BASE_URL', '').strip().rstrip('/')
        url = urlsplit(endpoint)
        if (url.scheme != 'https' or not url.hostname or url.username or url.password or url.query or url.fragment
                or '{' in endpoint or '}' in endpoint or not url.path.endswith('/compatible-mode/v1')):
            raise ValueError('Set QWEN_BASE_URL to your real HTTPS compatible-mode/v1 endpoint; replace {WorkspaceId} with the Singapore workspace ID.')
        env['QWEN_BASE_URL'] = endpoint
        env['QWEN_API_KEY'] = env['QWEN_API_KEY'].strip()
        env['QWEN_CHAT_MODEL'] = env.get('QWEN_CHAT_MODEL', '').strip() or 'qwen-plus'
    return env


def validate_configuration(env):
    # Match the API's import-time settings and relative tokenizer path without
    # opening the database. Only return known diagnostics, never raw values.
    check = """
import sys
try:
    from app.config import Settings
    from app.context_selection import TokenCounter
    settings = Settings()
except ValueError:
    print('Invalid numeric API setting. Check the numbers in your configuration.')
    sys.exit(1)
try:
    settings.validate()
except RuntimeError as error:
    print(error)
    sys.exit(1)
try:
    TokenCounter(settings.qwen_tokenizer_path)
except Exception:
    print('QWEN_TOKENIZER_PATH must point to a readable, valid tokenizer.json.')
    sys.exit(1)
"""
    result = subprocess.run([sys.executable, '-c', check], cwd=ROOT / 'api', env=env,
                            capture_output=True, text=True, encoding='utf-8')
    if result.returncode:
        raise ValueError(result.stdout.strip() or 'Could not load API configuration. Check API dependencies and settings.')


def run_checks(args, data, node, env, web_env):
    if args.live_qwen:
        # Only the API needs provider credentials. The client uses local HTTP.
        subprocess.run([sys.executable, 'tests/qwen_chat.py', '--live-qwen', str(data)], cwd=ROOT, env=web_env, check=True)
        return
    if args.load_test:
        command = [sys.executable, 'tests/chat_load.py', str(data)]
        if args.load_levels is not None:
            command.extend(['--levels', args.load_levels])
        if args.load_rounds is not None:
            command.extend(['--rounds', str(args.load_rounds)])
        result = subprocess.run(command, cwd=ROOT, env=env)
        if result.returncode:
            raise SystemExit(result.returncode)
    if args.latency:
        subprocess.run([node, 'tests/browser-latency.cjs'], cwd=ROOT, env=web_env, check=True)
    if args.smoke or args.browser:
        subprocess.run([sys.executable, 'tests/http_smoke.py'], cwd=ROOT, env=web_env, check=True)
    if args.browser:
        subprocess.run([node, 'tests/browser-smoke.cjs'], cwd=ROOT, env=web_env, check=True)
        subprocess.run([node, 'tests/pwa-smoke.cjs'], cwd=ROOT, env=web_env, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--build', action='store_true', help='Build the web app before starting')
    parser.add_argument('--smoke', action='store_true', help='Run HTTP checks with a temporary database and exit')
    parser.add_argument('--browser', action='store_true', help='Also run browser checks (requires web Playwright)')
    parser.add_argument('--latency', action='store_true', help='Measure click-to-reply in a local mock browser session')
    parser.add_argument('--load-test', action='store_true', help='Measure mock streaming throughput with temporary users')
    parser.add_argument('--load-levels', help='Comma-separated concurrency levels for --load-test')
    parser.add_argument('--load-rounds', type=int, help='Rounds at each concurrency level for --load-test')
    parser.add_argument('--live-qwen', action='store_true',
                        help='Spend real Qwen quota on a synthetic profile and six chat turns in a temporary database')
    parser.add_argument('--provider', choices=['mock', 'qwen'], help='Override AI_PROVIDER from .env for normal startup')
    parser.add_argument('--check-config', action='store_true', help='Validate configuration without starting services or calling the model')
    args = parser.parse_args()
    mock_checks = args.smoke or args.browser or args.latency or args.load_test
    if not args.load_test and (args.load_levels is not None or args.load_rounds is not None):
        parser.error('Load options require --load-test.')
    if mock_checks and (args.provider == 'qwen' or args.live_qwen):
        parser.error('Smoke, browser and load checks use mock only. Run --live-qwen separately.')
    if args.live_qwen and args.provider == 'mock':
        parser.error('--live-qwen cannot use --provider mock.')
    try:
        env = build_environment(ROOT / '.local', 'qwen' if args.live_qwen else args.provider, mock_checks)
        if args.load_test:
            # The synthetic workload can exceed the default lifetime site budget.
            env['SITE_TOKEN_LIMIT'] = '20000000'
        validate_configuration(env)
    except ValueError as error:
        parser.error(str(error))
    if args.check_config:
        print(f'Configuration valid for {env["AI_PROVIDER"]}. No API request was made.')
        return
    web_env = runtime_environment()
    node = shutil.which('node')
    if not node:
        raise RuntimeError('Node.js is required; install Node 22 and add it to PATH.')
    next_cli = ROOT / 'web/node_modules/next/dist/bin/next'
    if not next_cli.exists():
        raise RuntimeError('Install web dependencies first: cd web && npm ci')
    # Refuse to test another app or stop a service we did not start.
    for port in (3000, 8000):
        with socket.socket() as probe:
            try:
                probe.bind(('127.0.0.1', port))
            except OSError as error:
                raise RuntimeError(f'Port {port} is in use. Stop its service before running Near.') from error
    with tempfile.TemporaryDirectory(prefix='near-smoke-') as temporary:
        isolated = mock_checks or args.live_qwen
        data = Path(temporary) if isolated else ROOT / '.local'
        data.mkdir(exist_ok=True)
        env['DATABASE_URL'] = 'sqlite:///' + (data / 'near.db').as_posix()
        if args.build:
            subprocess.run([node, str(next_cli), 'build', '--webpack'], cwd=ROOT / 'web', env=web_env, check=True)
        if not (ROOT / 'web/.next/standalone/server.js').exists():
            raise RuntimeError('No production build found. Run this command again with --build.')
        # A paid check needs the provider only in the API. Keep migrations and
        # the cleanup worker on the same temporary database without the key.
        auxiliary_env = build_environment(data, test_mode=True) if args.live_qwen else env
        subprocess.run([sys.executable, '-m', 'alembic', 'upgrade', 'head'], cwd=ROOT / 'api', env=auxiliary_env, check=True)
        api = [sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000']
        if args.load_test:
            api.append('--no-access-log')
        processes = []
        try:
            for command, cwd, child_env in [
                (api, ROOT / 'api', env),
                ([sys.executable, '-m', 'app.worker', 'local'], ROOT / 'api', auxiliary_env),
                ([node, 'scripts/start.mjs'], ROOT / 'web', web_env),
            ]:
                processes.append(subprocess.Popen(command, cwd=cwd, env=child_env))
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            deadline = time.monotonic() + 60
            while True:
                if any(process.poll() is not None for process in processes):
                    raise RuntimeError('A local service exited; see its error above.')
                try:
                    # Wait for the API before asking the Web proxy to forward traffic.
                    with opener.open('http://127.0.0.1:8000/v1/ready', timeout=2) as response:
                        if response.status != 200:
                            raise OSError('API not ready')
                    with opener.open('http://127.0.0.1:3000/v1/ready', timeout=2) as response:
                        if response.status == 200:
                            break
                except OSError:
                    pass
                if time.monotonic() >= deadline:
                    raise RuntimeError('Services did not become ready within 60 seconds.')
                time.sleep(0.25)
            print(f'Near is ready: http://localhost:3000 ({env["AI_PROVIDER"]} AI, local email codes). Ctrl+C to stop.', flush=True)
            if isolated:
                run_checks(args, data, node, env, web_env)
            else:
                while all(process.poll() is None for process in processes):
                    time.sleep(1)
                raise RuntimeError('A local service stopped unexpectedly.')
        except KeyboardInterrupt:
            print('\nStopping Near.')
            if isolated:
                raise SystemExit(130)
        finally:
            for process in reversed(processes):
                if process.poll() is None:
                    process.terminate()
            for process in processes:
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


if __name__ == '__main__':
    main()
