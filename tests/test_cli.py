from collect_prices.cli import main


def test_main_without_arguments_succeeds() -> None:
    assert main([]) == 0
