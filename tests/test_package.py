import canitrace


def test_version_is_exposed() -> None:
    assert canitrace.__version__ == "0.0.0"
