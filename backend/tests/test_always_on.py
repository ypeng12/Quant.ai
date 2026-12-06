import threading

from app.broker import always_on


class FakeRunner:
    def __init__(self, connected=True, is_paper=True, start_ok=True):
        self.is_running = False
        self._loop_thread = None
        self._broker_connection = {"connected": connected, "is_paper": is_paper}
        self.start_ok = start_ok
        self.starts = 0
        self.logs = []

    def init_alpaca_adapter(self):
        pass

    def add_log(self, msg):
        self.logs.append(msg)

    def start(self):
        self.starts += 1
        if self.start_ok:
            self.is_running = True
            self._loop_thread = threading.Thread(target=threading.Event().wait, daemon=True)
            self._loop_thread.start()
        return self.start_ok


def test_starts_stopped_paper_runner():
    runner = FakeRunner()
    assert always_on.ensure_running(runner) == "started"
    assert always_on.ensure_running(runner) == "running"
    assert runner.starts == 1


def test_never_auto_starts_live_account():
    runner = FakeRunner(is_paper=False)
    assert always_on.ensure_running(runner) == "not_paper"
    assert runner.starts == 0


def test_waits_for_broker():
    runner = FakeRunner(connected=False)
    assert always_on.ensure_running(runner) == "broker_unavailable"
    assert runner.starts == 0


def test_restarts_dead_loop_thread():
    runner = FakeRunner()
    runner.is_running = True
    runner._loop_thread = threading.Thread(target=lambda: None)
    runner._loop_thread.start(); runner._loop_thread.join()
    assert always_on.ensure_running(runner) == "started"
    assert runner.starts == 1


def test_disable_switch(monkeypatch):
    monkeypatch.setenv("QUANT_ALWAYS_ON", "0")
    assert not always_on.enabled()
    assert always_on.start_supervisor(FakeRunner()) is None
