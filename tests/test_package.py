import gotblocked


def test_version_is_a_string() -> None:
    assert isinstance(gotblocked.__version__, str)
