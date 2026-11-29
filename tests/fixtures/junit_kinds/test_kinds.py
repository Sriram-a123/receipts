import pytest

@pytest.fixture
def broken():
    raise RuntimeError("setup broke")

def test_assert():
    assert 1 == 2

def test_raises():
    with pytest.raises(ValueError):
        pass

def test_type_error():
    len(5)

def test_name_error():
    missing_name  # noqa

def test_setup(broken):
    pass
