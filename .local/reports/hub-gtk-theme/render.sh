#!/bin/bash
set -eu
export HUB_TEST_XVFB=1 GDK_BACKEND=x11 GSK_RENDERER=cairo GTK_A11Y=none TZ=UTC PYTHONPATH=.
xvfb-run -a -s '-screen 0 1024x768x24' env DBUS_SESSION_BUS_ADDRESS=disabled: GIO_USE_VFS=local GDK_DEBUG=gl-disable /usr/bin/python3 "$(dirname "$0")/capture.py"
