"""Standard-library launchers; each application retains its own working directory."""

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / 'backend-tiger-ai'
FRONTEND = ROOT / 'front-tiger-ai'


class SetupError(Exception):
    pass


@dataclass(frozen=True)
class Command:
    name: str
    argv: list
    cwd: Path


def require_backend():
    if not (BACKEND / 'smart_money_agent/pyproject.toml').is_file():
        raise SetupError('Backend source is missing: backend-tiger-ai/')


def backend_python():
    require_backend()
    executable = BACKEND / '.venv/bin/python'
    if not executable.is_file():
        raise SetupError('Backend environment is missing. Run make install-backend.')
    return str(executable)


def npm():
    if not (FRONTEND / 'package.json').is_file():
        raise SetupError('Frontend source is missing: front-tiger-ai/. Use make backend until it is contributed.')
    executable = shutil.which('npm')
    node = shutil.which('node')
    if not executable or not node:
        raise SetupError('Node.js 22+ and npm are required for the frontend.')
    version = subprocess.check_output([node, '--version'], text=True).strip()
    if int(version.lstrip('v').split('.')[0]) < 22:
        raise SetupError('Node.js 22+ is required; found ' + version)
    return executable


def command(action, extra=()):
    extra = list(extra)
    if extra[:1] == ['--']:
        extra = extra[1:]
    if action == 'backend':
        return Command(action, [backend_python(), '-m', 'smart_money_agent', *extra], BACKEND)
    if action == 'frontend':
        if not (FRONTEND / 'node_modules').is_dir():
            raise SetupError('Frontend dependencies are missing. Run make install-frontend.')
        return Command(action, [npm(), 'run', 'dev', '--', '--strictPort', *extra], FRONTEND)
    if action == 'etl':
        return Command(action, [backend_python(), '-m', 'data_etl', *extra], BACKEND / 'data_etl')
    if action == 'test-backend':
        return Command(action, [backend_python(), '-m', 'pytest', '-m', 'not live_jev', *extra], BACKEND)
    if action in {'test-frontend', 'build-frontend'}:
        argv = [npm(), 'test'] if action == 'test-frontend' else [npm(), 'run', 'build']
        return Command(action, [*argv, *(['--', *extra] if extra else [])], FRONTEND)
    if action in {'eval', 'repeat'}:
        module = 'eval_suite_cli' if action == 'eval' else 'repeat_cli'
        return Command(action, [backend_python(), '-m', 'smart_money_agent.' + module, *extra], BACKEND)
    raise SetupError('Unknown application command: ' + action)


def port_available(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(('127.0.0.1', port))
        except OSError as error:
            raise SetupError(f'Port {port} is unavailable. Stop the old service in its own terminal first.') from error


def stop(children):
    for process in children:
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    for process in children:
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()


def serve(commands):
    # Refuse conflicts before starting anything; never kill unrelated processes.
    for spec in commands:
        port_available(8000 if spec.name == 'backend' else 5173)
    children = []
    previous = signal.getsignal(signal.SIGTERM)

    def terminate(_signal, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    try:
        for spec in commands:
            print(f'[FinTiger AI] Starting {spec.name} in {spec.cwd}', flush=True)
            children.append(subprocess.Popen(spec.argv, cwd=spec.cwd, start_new_session=True))
        while True:
            for spec, process in zip(commands, children):
                code = process.poll()
                if code is not None:
                    print(f'[FinTiger AI] {spec.name} exited with code {code}.', flush=True)
                    return code if code else 1
            time.sleep(.2)
    except KeyboardInterrupt:
        print('\n[FinTiger AI] Stopping application processes.', flush=True)
        return 0
    finally:
        stop(children)
        signal.signal(signal.SIGTERM, previous)


def run(spec):
    return subprocess.run(spec.argv, cwd=spec.cwd, check=False).returncode


def install_backend():
    require_backend()
    python = shutil.which('python3.12')
    if python is None:
        raise SetupError('Install Python 3.12 before running make install-backend.')
    environment = BACKEND / '.venv'
    if not environment.exists():
        subprocess.run([python, '-m', 'venv', str(environment)], check=True)
    subprocess.run([
        backend_python(), '-m', 'pip', 'install', '--disable-pip-version-check',
        '-r', 'requirements-dev.txt',
    ], cwd=BACKEND, check=True)
    subprocess.run([
        backend_python(), '-m', 'pip', 'install', '--no-build-isolation', '--no-deps',
        '-e', 'data_etl', '-e', 'smart_money_agent',
    ], cwd=BACKEND, check=True)
    return 0


def check():
    executable = backend_python()
    npm()
    missing = []
    for path in [BACKEND/'smart_money_agent/.env', BACKEND/'data_etl/.env', FRONTEND/'.env.local']:
        present = path.is_file()
        print(f'{path.relative_to(ROOT)}: ' + ('present' if present else 'missing'))
        if not present:
            missing.append(str(path.relative_to(ROOT)))
    if not (FRONTEND/'node_modules').is_dir():
        missing.append('front-tiger-ai/node_modules (run make install-frontend)')
    result = subprocess.run([executable, '-c', 'import smart_money_agent, data_etl, fastapi, psycopg, langchain_core'], cwd=BACKEND, check=False)
    if result.returncode:
        return result.returncode
    if missing:
        raise SetupError('Complete local setup: ' + ', '.join(missing))
    print('Dependencies and configuration files are present. No database or model requests were made.')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description='FinTiger AI monorepo commands. Application configuration stays in each application directory.')
    parser.add_argument('action', nargs='?', default='help', choices=[
        'help', 'check', 'install-backend', 'install-frontend', 'backend', 'frontend', 'dev',
        'etl', 'test', 'test-backend', 'test-frontend', 'build-frontend', 'eval', 'repeat',
    ])
    parser.add_argument('args', nargs=argparse.REMAINDER, help='arguments passed through to the selected application command')
    args = parser.parse_args(argv)
    if args.action == 'help':
        parser.print_help()
        return 0
    try:
        if args.action == 'install-backend':
            return install_backend()
        if args.action == 'install-frontend':
            return subprocess.run([npm(), 'ci', '--no-audit', '--no-fund'], cwd=FRONTEND, check=False).returncode
        if args.action == 'check':
            return check()
        if args.action == 'dev':
            return serve([command('backend'), command('frontend')])
        if args.action in {'backend', 'frontend'}:
            return serve([command(args.action, args.args)])
        if args.action == 'test':
            specs = [Command('launcher-tests', [sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-v'], ROOT),
                     command('test-backend', args.args), command('build-frontend'), command('test-frontend')]
            for spec in specs:
                result = run(spec)
                if result:
                    return result
            return 0
        if args.action == 'test-frontend':
            result = run(command('build-frontend'))
            if result:
                return result
        return run(command(args.action, args.args))
    except SetupError as error:
        print('[FinTiger AI] ' + str(error), file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as error:
        print(f'[FinTiger AI] Setup command failed with exit code {error.returncode}.', file=sys.stderr)
        return error.returncode
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
