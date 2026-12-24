"""Explicitly retain the original small corpus for historical regression tests."""

from importlib.resources import files
from data_etl.providers.mock import MockDuneProvider


class RegressionDuneProvider(MockDuneProvider):
    def __init__(self, fixture_path=None):
        super().__init__(fixture_path or files("data_etl").joinpath("fixtures/wallets_legacy_v1.json"))
