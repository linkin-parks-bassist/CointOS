"""A dormant worker wakes on native process death without maintenance polling."""
import pytest
import os
import subprocess
import threading
import time
import unittest
from cointos_scheduler.worker import _wait_for_commit

pytestmark = pytest.mark.slow

@unittest.skipUnless(hasattr(os,'pidfd_open'),'Linux pidfd required')
class IdleNativeExit(unittest.TestCase):
    def test_process_exit_wakes_indefinite_wait_without_database_change(self):
        read_fd,write_fd=os.pipe2(os.O_NONBLOCK|os.O_CLOEXEC)
        process=subprocess.Popen(['sleep','30'])
        pidfd=os.pidfd_open(process.pid)
        result=[]
        thread=threading.Thread(target=lambda:result.append(_wait_for_commit(read_fd,None,7,None,pidfd)))
        try:
            thread.start();process.terminate();process.wait(timeout=2);thread.join(timeout=1)
            self.assertFalse(thread.is_alive())
            self.assertEqual(result,[7])
        finally:
            if process.poll() is None:process.kill();process.wait()
            os.close(pidfd);os.close(read_fd);os.close(write_fd)
