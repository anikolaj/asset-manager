from datetime import date, timedelta
from math import sqrt
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from asset_manager.analyze import analyze, calculate_portfolio_annual_volatility, validate_weights
from asset_manager.cli import CLI


def history(values, start=date(2026, 1, 5)):
    return {start + timedelta(days=i): value for i, value in enumerate(values)}


def test_portfolio_volatility_uses_sample_covariance_and_matches_weight_labels():
    # Weighted daily returns are +6%, -2%, -4%; sample variance is 0.0028.
    returns = pd.DataFrame({"B": [0, 0.1, -0.1], "A": [0.1, -0.1, 0]})
    assert calculate_portfolio_annual_volatility({"A": 0.6, "B": 0.4}, returns) == pytest.approx(0.84)


def test_single_asset_portfolio_matches_asset_volatility():
    returns = pd.DataFrame({"A": [0.1, -0.1, 0]})
    assert calculate_portfolio_annual_volatility({"A": 1}, returns) == pytest.approx(0.1 * sqrt(252))


def test_opposite_returns_cancel_in_equal_weight_portfolio():
    returns = pd.DataFrame({"A": [0.1, -0.1, 0], "B": [-0.1, 0.1, 0]})
    assert calculate_portfolio_annual_volatility({"A": 0.5, "B": 0.5}, returns) == pytest.approx(0)


def test_constant_returns_have_zero_portfolio_volatility():
    returns = pd.DataFrame({"A": [0, 0, 0], "B": [0, 0, 0]})
    assert calculate_portfolio_annual_volatility({"A": 0.5, "B": 0.5}, returns) == 0


def test_covariance_uses_only_return_dates_valid_for_every_holding():
    returns = pd.DataFrame({"A": [100, 0.1, -0.1, 0], "B": [float("nan"), 0, 0.1, -0.1]})
    assert calculate_portfolio_annual_volatility({"A": 0.6, "B": 0.4}, returns) == pytest.approx(0.84)


@pytest.mark.parametrize("weights", [
    {}, {"A": -0.1, "B": 1.1}, {"A": float("nan")}, {"A": float("inf")},
    {"A": 0}, {"A": 0.9}, {"A": 1.1}, {"A": 1e308, "B": 1e308},
])
def test_invalid_weights_are_rejected_before_fetching_data(weights):
    service = MagicMock()
    with pytest.raises(ValueError):
        analyze(weights, service)
    service.get_price_history.assert_not_called()


def test_weight_validation_allows_small_floating_point_difference():
    validate_weights({"A": 0.6, "B": 0.4000000001})


def test_missing_holding_returns_are_rejected():
    with pytest.raises(ValueError, match="every ticker"):
        calculate_portfolio_annual_volatility({"A": 0.5, "B": 0.5}, pd.DataFrame({"A": [0.1, 0.2]}))


@pytest.mark.parametrize("values", [[], [0.1]])
def test_insufficient_shared_returns_are_rejected(values):
    with pytest.raises(ValueError, match="two shared daily returns"):
        calculate_portfolio_annual_volatility({"A": 1}, pd.DataFrame({"A": values}))


def test_analyze_prints_asset_and_portfolio_volatility_and_fetches_once(capsys):
    service = MagicMock()
    service.get_price_history.side_effect = [history([100, 110, 99, 99]), history([100, 100, 110, 99])]

    analyze({"A": 0.6, "B": 0.4}, service)

    output = capsys.readouterr().out
    assert "Annual Volatility" in output
    assert next(line for line in output.splitlines() if line.startswith("A ")).split() == ["A", "60.00%", "158.75%"]
    assert next(line for line in output.splitlines() if line.startswith("B ")).split() == ["B", "40.00%", "158.75%"]
    assert "Portfolio Analysis\n" + "-" * 32 in output
    assert "Annualized Volatility  84.00%" in output
    assert service.get_price_history.call_count == 2
    assert [call.args[0] for call in service.get_price_history.call_args_list] == ["A", "B"]
    _, start, end = service.get_price_history.call_args.args
    assert start == date(date.today().year - 5, date.today().month, 1)
    assert end == date.today()


def test_analyze_uses_same_overlap_for_asset_and_portfolio_volatility(capsys):
    start = date(2026, 1, 5)
    service = MagicMock()
    service.get_price_history.side_effect = [
        history([1, 100, 110, 99, 99], start),
        history([100, 110, 99], start + timedelta(days=2)),
    ]

    analyze({"A": 0.6, "B": 0.4}, service)

    output = capsys.readouterr().out
    assert next(line for line in output.splitlines() if line.startswith("A ")).split() == ["A", "60.00%", "112.25%"]
    assert next(line for line in output.splitlines() if line.startswith("B ")).split() == ["B", "40.00%", "224.50%"]
    assert "Annualized Volatility  22.45%" in output


@pytest.mark.parametrize("missing", [{}, RuntimeError("Unavailable")])
def test_analyze_does_not_silently_drop_unavailable_holdings(missing, capsys):
    service = MagicMock()
    service.get_price_history.side_effect = [history([100, 110, 99]), missing]
    with pytest.raises(ValueError, match="B"):
        analyze({"A": 0.6, "B": 0.4}, service)
    assert "Portfolio Analysis" not in capsys.readouterr().out


@pytest.mark.parametrize("invalid", [float("nan"), 0, float("inf")])
def test_analyze_does_not_bridge_gaps_to_create_shared_returns(invalid):
    service = MagicMock()
    service.get_price_history.side_effect = [
        history([100, 110, 99, 100]), history([100, invalid, 99, 100]),
    ]
    with pytest.raises(ValueError, match="two shared daily returns"):
        analyze({"A": 0.5, "B": 0.5}, service)


def test_cli_passes_weights_and_configured_service_to_analyze():
    service = MagicMock()
    cli = CLI(MagicMock(), MagicMock(), service, MagicMock())
    with patch("asset_manager.cli.cli_new.analyze") as run_analysis:
        cli.onecmd("analyze spy:0.60 IEF:0.25 GLD:0.15")
    run_analysis.assert_called_once_with({"SPY": 0.60, "IEF": 0.25, "GLD": 0.15}, equity_service=service)


def test_cli_reports_invalid_weights_without_fetching_data(capsys):
    service = MagicMock()
    cli = CLI(MagicMock(), MagicMock(), service, MagicMock())
    cli.onecmd("analyze SPY:0.60 IEF:0.25")
    assert "UNABLE TO ANALYZE - Weights must sum to 1" in capsys.readouterr().out
    service.get_price_history.assert_not_called()
