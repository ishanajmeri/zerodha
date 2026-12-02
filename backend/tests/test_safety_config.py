import os
import subprocess
import sys


def test_live_execution_is_disabled_by_default():
    env = os.environ.copy()
    env.pop("EXECUTION_MODE", None)
    env.pop("LIVE_TRADING_ENABLED", None)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from app.config import settings; "
            "assert settings.execution_mode == 'paper'; "
            "assert settings.live_trading_enabled is False",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_live_execution_configuration_is_rejected():
    env = os.environ.copy()
    env["EXECUTION_MODE"] = "live"
    env["LIVE_TRADING_ENABLED"] = "true"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from app.config import settings",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "Live execution is not implemented in V1" in result.stderr


def test_compounding_needs_an_account():
    env = os.environ.copy()
    env["TRADING_COMPOUND_SINCE"] = "2026-11-30"
    env["TRADING_ACCOUNT_CAPITAL_INR"] = "0"  # set, not removed, so a local .env cannot fill them in
    env["TRADING_ACCOUNT_STRATEGIES"] = ""
    result = subprocess.run([sys.executable, "-c", "from app.config import settings"], env=env, capture_output=True,
                            text=True)
    assert result.returncode != 0
    assert "TRADING_COMPOUND_SINCE needs" in result.stderr
