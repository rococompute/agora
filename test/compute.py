#!/usr/bin/env python3
"""Exercise placement, console, network, input disk, and lease lifetime without a VM."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import platform
import runpy
from unittest.mock import Mock, patch
import signal
import socket
import struct
import subprocess
import tempfile
import select
import unittest

SELECTOR = Path(__file__).resolve().parents[1] / 'scripts/compute-hvt'


class Placement(unittest.TestCase):
    def test_preference_fallback_and_wait(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls = root/'calls'
            local = root/'local'
            local.write_text("""#!/bin/sh
if [ "$1" = --memory-budget ]; then
    echo "limit_mib=$(cat "$AGORA_HOME/capacity") reserved_mib=0"
else
    echo local >> "$AGORA_HOME/calls"
fi
""")
            local.chmod(0o700)
            transport = root/'tailscale'
            transport.write_text("""#!/bin/sh
echo "$2" >> "$AGORA_HOME/calls"
exit 1
""")
            transport.chmod(0o700)
            (root/'compute.json').write_text(json.dumps(dict(local=str(local), runners=[
                dict(id='preferred', ssh='user@runner', tender='/tender', receiver='/receiver')])))
            machine = 183 if platform.machine() in ('aarch64', 'arm64') else 62
            image = root/'guest.hvt'
            image.write_bytes(struct.pack('<16sHHIQQQIHHHHHH', b'\x7fELF\x02\x01', 2, machine, 1,
                                          0, 64, 0, 0, 64, 56, 1, 0, 0, 0)
                              + struct.pack('<IIQQQQQQ', 1, 5, 0, 0, 0, 120, 120, 65536))
            env = dict(os.environ, AGORA_HOME=tmp, AGORA_TARGET_HOST='preferred',
                       AGORA_PLACEMENT_FILE=str(root/'lease'), PATH=tmp+':'+os.environ['PATH'])
            (root/'capacity').write_text('0')
            with subprocess.Popen([SELECTOR,'--mem=64','--',image], env=env,
                                  stderr=subprocess.PIPE, text=True) as proc:
                try:
                    self.assertTrue(select.select([proc.stderr], [], [], 5)[0])
                    self.assertIn('waiting for a compatible host', proc.stderr.readline())
                    self.assertEqual(calls.read_text().splitlines(), ['user@runner'])
                    self.assertIsNone(proc.poll())
                    self.assertEqual(json.loads((root/'lease').read_text()), {'state':'waiting'})
                    (root/'capacity').write_text('128')
                    _, log = proc.communicate(timeout=8)
                    self.assertEqual(proc.returncode, 0, log)
                    self.assertEqual(calls.read_text().splitlines(), ['user@runner','user@runner','local'])
                finally:
                    if proc.poll() is None:
                        proc.terminate()

            # The same unavailable runner is a binding reservation for an orchestrator.
            # Local capacity is now ample, but the guest must stay queued.
            calls.write_text("")
            with subprocess.Popen([SELECTOR, '--mem=64', '--', image],
                                  env=dict(env, AGORA_REQUIRED_HOST='preferred'),
                                  stderr=subprocess.PIPE, text=True) as proc:
                try:
                    self.assertTrue(select.select([proc.stderr], [], [], 5)[0])
                    self.assertIn('waiting for a compatible host', proc.stderr.readline())
                    self.assertEqual(calls.read_text().splitlines(), ['user@runner'])
                    self.assertIsNone(proc.poll())
                finally:
                    proc.terminate()

    def test_cross_architecture_fallback(self):
        # The Windows receiver declines after it has seen the x86 manifest.
        # The next candidate must receive the original ARM image and disk.
        selector = runpy.run_path(str(SELECTOR))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def image(name, machine):
                path = root / name
                path.write_bytes(struct.pack("<16sHHIQQQIHHHHHH", b"\x7fELF\x02\x01", 2, machine, 1,
                                             0, 64, 0, 0, 64, 56, 1, 0, 0, 0)
                                 + struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, 120, 120, 4096))
                return str(path)
            arm = image("arm.hvt", 183)
            x86 = image("x86.hvt", 62)
            helper = root / "variant.py"
            helper.write_text("import json,sys\na=json.load(sys.stdin); a[-1]=" + repr(x86) +
                              "\nprint(json.dumps(a))\n")
            transport = root / "tailscale"
            transport.write_text("""#!/usr/bin/env python3
import json,os,struct,sys
s=sys.stdin.buffer
assert s.read(1)==b'M'
m=json.loads(s.read(struct.unpack('!I',s.read(4))[0]))
with open(os.environ['AGORA_HOME']+'/seen','a') as f: print(m['machine'],file=f)
sys.stdout.buffer.write(b'B'+bytes(4))
""")
            transport.chmod(0o700)
            local = root / "local"
            local.write_text('#!/bin/sh\necho limit_mib=4096 reserved_mib=0\n')
            local.chmod(0o700)
            candidates = dict(windows=dict(architecture="x86_64", ssh="windows", receiver="receive", tender="runner"),
                              local=dict(architecture="aarch64"))
            args = ["--mem=64", "--", arm]
            native = (args, 64, [Path(arm)], None, args, "aarch64", 4096)
            (root / "scripts").mkdir()
            (root / "scripts/x86-cdp").write_bytes(helper.read_bytes())
            for env in ({"KYKEON_THREAD_VARIANT": str(helper)},
                        {"AGORA_IMAGE_ID": "unikernel-browser", "KYKEON_BROWSER_REPO": tmp}):
                with self.subTest(env=env), patch.dict(os.environ, env, AGORA_HOME=tmp,
                        PATH=tmp+":"+os.environ["PATH"]), patch.object(os, "execv", side_effect=SystemExit) as boot:
                    scratch = root / "scratch"
                    scratch.mkdir()
                    with self.assertRaises(SystemExit):
                        selector["place_images"](list(candidates), candidates, str(local),
                                                 {"aarch64": native}, native, scratch)
                    boot.assert_called_once_with(str(local), [str(local), *args])
            self.assertEqual((root/"seen").read_text().splitlines(), ["x86_64", "x86_64"])

    def test_browser_variant_preserves_network_and_uses_browser_abi(self):
        # Exercise the browser's actual image provider independently of the
        # coordinator OS and the installed guest artifacts.
        provider = SELECTOR.parents[2] / 'unikernel-browser/scripts/x86-cdp'
        if not provider.is_file():
            self.skipTest('requires the sibling browser checkout')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / '_build/x86_64'
            directory.mkdir(parents=True)
            (directory / 'rootfs.tar').write_bytes(bytes(2048))
            (directory / 'browser-net.hvt').touch()
            variant = runpy.run_path(str(provider))['variant']
            native = ['--net:service=@7', '--net-mac:service=00:11:22:33:44:55',
                      '--mem=4096', '--block:rootfs=/arm/disk', '--block-sector-size:rootfs=4096',
                      '--', '/arm/kernel', '--cmd=arm-only']
            with patch.dict(variant.__globals__, repo=root), patch.dict(os.environ, {
                    'KYKEON_CDP_PORT': '9223', 'KYKEON_BROWSER_WEB': '0',
                    'KYKEON_VMNET_PEER': '192.168.105.2'}, clear=True):
                self.assertEqual(variant(native), [*native[:2], '--mem=2048',
                                 '--block:rootfs=' + str(directory / 'rootfs.tar'),
                                 '--block-sector-size:rootfs=2048', '--', str(directory / 'browser-net.hvt'),
                                 'lan-cdp', '9223', '192.168.105.2', 'about:blank'])
                (directory / 'browser-net.hvt').unlink()
                with self.assertRaises(SystemExit) as unavailable:
                    variant(native)
                self.assertEqual(unavailable.exception.code, 3)

    def test_cache_reuses_verified_base_and_keeps_workspace_private(self):
        protocol = runpy.run_path(str(SELECTOR))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            disk = root / 'agent.tar'
            prefix = b'public agent image'
            (root / 'agent-base.json').write_text(json.dumps(['codex.tar', len(prefix)]))
            kernel = root / 'agent.hvt'
            kernel.write_bytes(b'kernel')
            for run, expected in enumerate(([0, 1], [], [1], [])):
                where = root / str(run)
                where.mkdir()
                disk.write_bytes(prefix + f'private workspace {run}'.encode())
                files = [kernel, disk]
                parts = protocol['prefixes'](files, root)
                blob = root / 'image-cache' / parts[1][2]
                if run == 2:
                    blob.write_bytes(b'!' * len(prefix))
                if run == 3:
                    blob.unlink()
                    seeds = root / 'images'
                    seeds.mkdir()
                    (seeds / 'codex.tar').write_bytes(prefix + bytes(1024))
                with ThreadPoolExecutor(1) as pool, ExitStack() as stack:
                    client, server = [stack.enter_context(sock) for sock in socket.socketpair()]
                    for sock in (client, server):
                        sock.settimeout(3)
                    left, right = [stack.enter_context(sock.makefile('rwb')) for sock in (client, server)]
                    received = pool.submit(protocol['receive_cached'], right, right, where,
                                           root / 'tender', [p.stat().st_size for p in files])
                    with patch.dict(protocol['send_cached'].__globals__, upload=Mock(wraps=protocol['upload'])):
                        upload = protocol['send_cached'].__globals__['upload']
                        self.assertTrue(protocol['send_cached'](left, left, files, parts))
                        self.assertEqual([files.index(c.args[1]) for c in upload.call_args_list
                                          if 'offset' not in c.kwargs], expected)
                    self.assertTrue(received.result(timeout=3))
                self.assertEqual((where / 'disk1').read_bytes(), disk.read_bytes())
                self.assertEqual(blob.read_bytes(), prefix)
                self.assertEqual(len(list(blob.parent.iterdir())), 2)

    def test_remote_guest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def executable(name, script):
                path = root / name
                path.write_text(script)
                path.chmod(0o700)
                return str(path)
            # A declined probe leaves a transport helper holding stderr.
            ssh = executable('tailscale', """#!/bin/sh
if [ "$2" = user@first ]; then
    sleep 20 </dev/null >/dev/null &
fi
exec sh -c "$3"
""")
            self.assertTrue(Path(ssh).is_file())
            local = executable('local', '#!/bin/sh\necho "guests=1 reserved_mib=64 limit_mib=64"\n')
            tender = executable('runner', """#!/usr/bin/env python3
import os, sys
from pathlib import Path
if '--memory-budget' in sys.argv:
    print('guests=0 reserved_mib=0 limit_mib=4096')
    sys.exit(0)
assert Path('disk1').read_bytes() == b'private disk'
fd = int(next(a.split('@')[1] for a in sys.argv if a.startswith('--net:')))
os.write(fd, b'outgoing')
assert os.read(fd, 100) == b'incoming'
print('ready', flush=True)
print(sys.stdin.readline().strip(), flush=True)
sys.exit(17)
""")
            (root/'compute.json').write_text(json.dumps(dict(local=local,runners=[
                dict(ssh='user@first',receiver=SELECTOR.as_posix(),tender=local),
                dict(ssh='user@second',receiver=SELECTOR.as_posix(),tender=tender)])))
            machine = 183 if platform.machine() in ('aarch64','arm64') else 62
            image = root/'guest.hvt'
            image.write_bytes(struct.pack('<16sHHIQQQIHHHHHH',b'\x7fELF\x02\x01',2,machine,1,
                                          0,64,0,0,64,56,1,0,0,0)
                              +struct.pack('<IIQQQQQQ',1,5,0,0,0,120,120,65536))
            disk = root/'root.tar'
            disk.write_bytes(b'private disk')
            lease = root/'placement.json'
            env=dict(os.environ,PATH=tmp+':'+os.environ['PATH'],AGORA_HOME=tmp,
                     AGORA_PLACEMENT_FILE=str(lease),SOLO5_HVT_READONLY_BLOCK='rootfs')
            client, device = socket.socketpair(socket.AF_UNIX,socket.SOCK_DGRAM)
            with client, device:
                client.settimeout(10)
                args = [SELECTOR,f'--net:service=@{device.fileno()}','--mem=128',
                        '--block:rootfs='+str(disk),'--',image]
                with subprocess.Popen(args,env=env,pass_fds=(device.fileno(),),
                                      stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as p:
                    try:
                        self.assertEqual(client.recv(100),b'outgoing')
                        client.send(b'incoming')
                        self.assertEqual(p.stdout.readline(),b'ready\n')
                        self.assertEqual(json.loads(lease.read_text())['remoteHost'],'second')
                        with lease.open('r+') as f:
                            with self.assertRaises(BlockingIOError):
                                fcntl.lockf(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
                        text,_=p.communicate(b'console input\n',timeout=10)
                        self.assertEqual(text,b'console input\n')
                        self.assertEqual(p.returncode,17)
                    finally:
                        if p.poll() is None:p.send_signal(signal.SIGTERM)
            with lease.open('r+') as f:
                fcntl.lockf(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.assertEqual(list(root.glob('guest-*')),[])


if __name__ == '__main__':
    unittest.main()
