import errno
from types import SimpleNamespace

import pyfuse3
import pytest
import trio

from telegram_fuse.fuse import FuseDrive


def test_read_errors_become_fuse_errors():
    def fail_read(fh, offset, size):
        raise FileNotFoundError("missing chunk")

    drive = FuseDrive(SimpleNamespace(read=fail_read))
    with pytest.raises(pyfuse3.FUSEError) as exc:
        trio.run(drive.read, 1, 0, 1)
    assert exc.value.errno == errno.ENOENT
