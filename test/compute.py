#!/usr/bin/env python3
"""Exercise placement, console, network, input disk, and lease lifetime without a VM."""
import fcntl
import json
import os
from pathlib import Path
import platform
import signal
import socket
import struct
import subprocess
import tempfile
import unittest

SELECTOR = Path(__file__).resolve().parents[1] / 'scripts/compute-hvt'


class Placement(unittest.TestCase):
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
