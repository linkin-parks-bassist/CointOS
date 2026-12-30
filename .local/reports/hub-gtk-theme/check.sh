#!/bin/bash
set -eu
export HUB_TEST_XVFB=1 GDK_BACKEND=x11 GSK_RENDERER=cairo GTK_A11Y=none
export DBUS_SESSION_BUS_ADDRESS=disabled: GIO_USE_VFS=local GDK_DEBUG=gl-disable
/usr/bin/python3 -I -m py_compile cointos/hub.py
echo 'py_compile passed'
xvfb-run -a python -c 'import sys; sys.path.append("/usr/lib/python3/dist-packages"); import pytest; sys.exit(pytest.main(sys.argv[1:]))' -v -m '' tests/cointos/test_desktop_hub.py tests/cointos/test_hub*.py
