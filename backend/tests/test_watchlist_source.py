import json

from app import config


def test_watchlist_reads_the_cloud_list_with_the_runner_credential_family(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "WATCHLIST_FILE", str(tmp_path / "watchlist.json"))
    for name in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY", "ALPACA_API_SECRET", "ALPACA_ACCOUNT_API_KEY",
                 "ALPACA_ACCOUNT_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APCA_API_KEY_ID", "k")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "s")
    seen = {}

    class Asset:
        def __init__(self, symbol):
            self.symbol = symbol

    class List:
        id, name = "w1", "PRIMARY_QUANT"
        assets = [Asset("SNDK"), Asset("NVDA"), Asset("MSTR")]

    class Client:
        def __init__(self, key, secret, paper):
            seen["creds"] = (key, secret, paper)

        def get_watchlists(self):
            return [List()]

        def get_watchlist_by_id(self, _):
            return List()

    import alpaca.trading.client as tc
    monkeypatch.setattr(tc, "TradingClient", Client)
    assert config.load_watchlist() == ["SNDK", "NVDA"]  # MSTR stays excluded
    assert seen["creds"] == ("k", "s", True)
    assert json.loads((tmp_path / "watchlist.json").read_text()) == ["SNDK", "NVDA"]


def test_default_watchlist_is_the_researched_large_caps(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "WATCHLIST_FILE", str(tmp_path / "missing.json"))
    monkeypatch.setattr(config, "_watchlist_client", lambda: None)
    assert config.load_watchlist() == ["SNDK", "NVDA", "TSLA", "AAPL", "MSFT", "AMZN", "META", "AMD"]
    assert "PLTR" not in config.DEFAULT_WATCHLIST
