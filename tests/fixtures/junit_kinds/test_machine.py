import errno


def test_memory():
    raise MemoryError()


def test_disk_full():
    raise OSError(errno.ENOSPC, "No space left on device")
