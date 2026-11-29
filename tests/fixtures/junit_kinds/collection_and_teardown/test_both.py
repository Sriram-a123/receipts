import pytest

@pytest.fixture
def broken_teardown():
    yield
    raise RuntimeError("teardown broke")

def test_both(broken_teardown):
    assert 1 == 2
