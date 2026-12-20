"""AI-HUB 设置页宿主管理接口的窄契约；测试不启动真实 Node 宿主。"""
import os
import subprocess
import tempfile
import unittest
from unittest import mock
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import ai_hub_control as AH
import remote


class AiHubControlTest(unittest.TestCase):
    def setUp(self):
        AH.NS = {'ROOT': ROOT, 'PORT': 47821, 'API': {}, 'log': lambda *args: None}

    def test_setup_registers_only_three_local_endpoints(self):
        AH.setup(AH.NS)
        self.assertEqual({'ai-hub-status', 'ai-hub-start', 'ai-hub-stop'}, {
            name for name in AH.NS['API'] if name.startswith('ai-hub-')
        })
        for name in ('ai-hub-status', 'ai-hub-start', 'ai-hub-stop'):
            self.assertIn(name, remote.BLOCK)

    def test_status_when_stopped(self):
        with mock.patch.object(AH, 'pid_alive', return_value=False), mock.patch.object(AH, 'read_json', return_value={}):
            value = AH.status()
        self.assertFalse(value['ready'])
        self.assertFalse(value['running'])
        self.assertEqual(value['devices'], 0)
        self.assertEqual(value['panel'], 'http://127.0.0.1:3080/api/relay/panel')

    def test_status_is_sanitized(self):
        def payload(url):
            if url == AH.HEALTH:
                return {'ok': True, 'service': 'dsh-mobile-plugin', 'instanceId': 'private-id'}
            return {
                'enabled': True,
                'pairingCode': 'never-return-this',
                'pairingTicket': 'never-return-this-either',
                'relayUrl': 'https://relay.example',
                'lan': {'enabled': True, 'state': 'listening', 'port': 51887},
                'devices': {'count': 2},
            }
        with mock.patch.object(AH, 'pid_alive', return_value=True), mock.patch.object(AH, 'read_json', side_effect=payload):
            value = AH.status()
        self.assertTrue(value['ready'] and value['running'] and value['enabled'])
        self.assertEqual(value['devices'], 2)
        self.assertTrue(value['relayConfigured'])
        serialized = str(value)
        self.assertNotIn('pairing', serialized)
        self.assertNotIn('relay.example', serialized)
        self.assertNotIn('private-id', serialized)

    def test_start_is_noop_when_already_ready(self):
        with mock.patch.object(AH, 'status', return_value={'ready': True}), mock.patch.object(AH, 'run_script') as run:
            AH.api_start({})
        run.assert_not_called()

    def test_start_and_stop_delegate_to_existing_scripts(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, 'ai_hub'))
            for name in ('start.sh', 'stop.sh'):
                open(os.path.join(root, 'ai_hub', name), 'w').close()
            AH.NS['ROOT'] = root
            completed = mock.Mock(returncode=0, stdout='', stderr='')
            with mock.patch.object(AH.subprocess, 'run', return_value=completed) as run, mock.patch.object(AH, 'status', return_value={'ready': True}):
                AH.api_stop({})
            self.assertTrue(run.call_args.args[0][0].endswith('/ai_hub/stop.sh'))

    def test_script_failure_does_not_return_process_output(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, 'ai_hub'))
            open(os.path.join(root, 'ai_hub', 'stop.sh'), 'w').close()
            AH.NS['ROOT'] = root
            failed = mock.Mock(returncode=1, stdout='sensitive-output', stderr='sensitive-output')
            with mock.patch.object(AH.subprocess, 'run', return_value=failed):
                with self.assertRaises(ValueError) as caught:
                    AH.api_stop({})
            self.assertNotIn('sensitive-output', str(caught.exception))


    def test_start_transport_flags(self):
        for args, expected in [([], '0'), (['--offline'], '1'), (['--all-transports'], '0')]:
            with self.subTest(args=args):
                with tempfile.TemporaryDirectory() as root:
                    fake = os.path.join(root, 'bin')
                    os.makedirs(fake)
                    log = os.path.join(root, 'mode.log')
                    tools = {
                        'pnpm': '#!/bin/sh\nexit 0\n',
                        'curl': '#!/bin/sh\nprintf \'%s\\n\' \'{"ok":true,"service":"dsh-mobile-plugin"}\'\n',
                        'node': '#!/bin/sh\nprintf \'%s\\n\' "$CWB_AI_HUB_OFFLINE" > "$FAKE_LOG"\n',
                    }
                    for name, content in tools.items():
                        path = os.path.join(fake, name)
                        with open(path, 'w') as f:
                            f.write(content)
                        os.chmod(path, 0o755)
                    path_env = fake + ':/usr/bin:/bin'
                    if not args:  # macOS 原生 App 没有加载用户 shell 的 PATH
                        nvm = os.path.join(root, '.nvm')
                        os.makedirs(os.path.join(nvm, 'alias'))
                        with open(os.path.join(nvm, 'alias', 'default'), 'w') as f:
                            f.write('24.22.1\n')
                        for tool, directory in [('node', '.nvm/versions/node/v24.22.1/bin'),
                                                ('pnpm', 'Library/pnpm')]:
                            os.makedirs(os.path.join(root, directory))
                            os.rename(os.path.join(fake, tool), os.path.join(root, directory, tool))
                    result = subprocess.run(
                        [os.path.join(ROOT, 'ai_hub', 'start.sh'), *args],
                        capture_output=True, text=True, timeout=10,
                        env=dict(HOME=root, PATH=path_env, FAKE_LOG=log,
                                 AI_HUB_PIDFILE=os.path.join(root, 'host.pid'), AI_HUB_DSH_HOME=os.path.join(root, 'dsh')),
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    with open(log) as f:
                        self.assertEqual(f.read().strip(), expected)

    def test_start_rejects_unknown_transport_argument(self):
        result = subprocess.run(
            [os.path.join(ROOT, 'ai_hub', 'start.sh'), '--unknown'],
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn('--all-transports', result.stderr)


if __name__ == '__main__':
    unittest.main()
