"""Inherited confinement allows subprocess null streams without opening unrelated writes."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class ConfinementDevices(unittest.TestCase):
    def test_descendant_can_redirect_dev_null_but_cannot_write_outside_station(self):
        with tempfile.TemporaryDirectory(prefix='generated-null-device-') as temporary:
            root=Path(temporary)
            work=root/'work';work.mkdir()
            outside=root/'ungranted';outside.write_text('generated boundary sentinel')
            code=r'''
from cointos_scheduler.confinement import restrict
from pathlib import Path
import subprocess,sys
work=Path(sys.argv[1]);outside=Path(sys.argv[2])
restrict([str(work),'/dev/null'],{'trees':[str(work),'/usr','/bin','/lib','/lib64','/dev']})
subprocess.run(['/bin/sh','-c','printf generated > /dev/null'],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True)
try:
    outside.write_text('not allowed')
except PermissionError:
    pass
else:
    raise AssertionError('outside write escaped confinement')
'''
            result=subprocess.run([sys.executable,'-c',code,str(work),str(outside)],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(outside.read_text(),'generated boundary sentinel')
