pytest_plugins = ["pytester"]


def test_environment_failure_shows_names_only(pytester, monkeypatch):
    monkeypatch.setenv("AAA_EXAMPLE", "invented-value-for-test")
    pytester.makepyfile(
        "import os\ndef test_missing():\n    environment = os.environ\n    environment['MISSING_EXAMPLE']\n"
    )
    result = pytester.runpytest_inprocess("--tb=long", "--showlocals", "-q", "-p", "no:cacheprovider")
    output = result.stdout.str()
    result.assert_outcomes(failed=1)
    assert "AAA_EXAMPLE" in output
    assert "invented-value-for-test" not in output
