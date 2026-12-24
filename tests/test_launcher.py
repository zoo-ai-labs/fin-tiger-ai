"""Check application boundaries without databases, models or listening sockets."""

import importlib.util
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('fin_tiger_launcher', ROOT/'scripts/dev.py')
launcher = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = launcher
spec.loader.exec_module(launcher)


class LauncherTests(unittest.TestCase):
    def test_backend_and_etl_keep_different_configuration_working_directories(self):
        with patch.object(launcher, 'backend_python', return_value='/new/backend/.venv/bin/python'):
            api = launcher.command('backend')
            etl = launcher.command('etl')
        self.assertEqual(api.cwd, ROOT/'backend-tiger-ai')
        self.assertEqual(etl.cwd, ROOT/'backend-tiger-ai/data_etl')
        self.assertEqual(api.argv[1:], ['-m', 'smart_money_agent'])
        self.assertEqual(etl.argv[1:], ['-m', 'data_etl'])

    def test_evaluation_arguments_and_configuration_paths_are_preserved(self):
        with patch.object(launcher, 'backend_python', return_value='python'):
            for action, module in [('eval', 'eval_suite_cli'), ('repeat', 'repeat_cli')]:
                spec = launcher.command(action, ['--', '--questions', 'Q6', '--mode', 'baseline'])
                self.assertEqual(spec.cwd, ROOT/'backend-tiger-ai')
                self.assertEqual(spec.argv, ['python', '-m', 'smart_money_agent.'+module,
                                             '--questions', 'Q6', '--mode', 'baseline'])

    def test_backend_test_default_excludes_real_models(self):
        with patch.object(launcher, 'backend_python', return_value='python'):
            spec = launcher.command('test-backend', ['-q'])
        self.assertEqual(spec.argv[1:], ['-m', 'pytest', '-m', 'not live_jev', '-q'])

    def test_missing_frontend_can_be_added_later(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(launcher, 'FRONTEND', Path(directory)/'pending'):
            with self.assertRaisesRegex(launcher.SetupError, 'Use make backend'):
                launcher.npm()

    def test_frontend_uses_child_working_directory_and_strict_port(self):
        with patch.object(launcher, 'npm', return_value='npm'), patch.object(Path, 'is_dir', return_value=True):
            spec = launcher.command('frontend')
        self.assertEqual(spec.cwd, ROOT/'front-tiger-ai')
        self.assertEqual(spec.argv, ['npm', 'run', 'dev', '--', '--strictPort'])

    def test_conflicting_ports_do_not_start_or_stop_any_process(self):
        with patch.object(socket.socket, 'bind', side_effect=OSError('occupied')):
            with patch.object(launcher.subprocess, 'Popen') as spawn, patch.object(launcher.os, 'killpg') as kill:
                with self.assertRaisesRegex(launcher.SetupError, '8000'):
                    launcher.serve([launcher.Command('backend', ['unused'], ROOT)])
                spawn.assert_not_called()
                kill.assert_not_called()

    def test_frontend_setup_never_uses_npm_install_or_changes_lockfile(self):
        with patch.object(launcher, 'npm', return_value='npm'), patch.object(launcher.subprocess, 'run') as run:
            run.return_value.returncode = 0
            self.assertEqual(launcher.main(['install-frontend']), 0)
        self.assertEqual(run.call_args.args[0], ['npm', 'ci', '--no-audit', '--no-fund'])
        self.assertEqual(run.call_args.kwargs['cwd'], ROOT/'front-tiger-ai')


if __name__ == '__main__':
    unittest.main()
