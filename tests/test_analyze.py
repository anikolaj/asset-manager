from datetime import date, timedelta
from math import sqrt
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from asset_manager.analyze import (
    analyze,
    calculate_annual_covariance,
    calculate_portfolio_annual_volatility,
    calculate_portfolio_returns,
    calculate_portfolio_values,
    calculate_risk_contributions,
    calculate_sharpe_ratio,
    validate_weights,
)
from asset_manager.cli import CLI
from asset_manager.cli.parsers import parse_analyze_arguments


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
    assert "Risk Contribution" in output
    assert next(line for line in output.splitlines() if line.startswith("A ")).split() == [
        "A", "60.00%", "158.75%", "85.71%",
    ]
    assert next(line for line in output.splitlines() if line.startswith("B ")).split() == [
        "B", "40.00%", "158.75%", "14.29%",
    ]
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
    assert next(line for line in output.splitlines() if line.startswith("A ")).split() == [
        "A", "60.00%", "112.25%", "-300.00%",
    ]
    assert next(line for line in output.splitlines() if line.startswith("B ")).split() == [
        "B", "40.00%", "224.50%", "400.00%",
    ]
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
    run_analysis.assert_called_once_with(
        {"SPY": 0.60, "IEF": 0.25, "GLD": 0.15}, equity_service=service, start_date=None, end_date=None,
    )


def test_cli_reports_invalid_weights_without_fetching_data(capsys):
    service = MagicMock()
    cli = CLI(MagicMock(), MagicMock(), service, MagicMock())
    cli.onecmd("analyze SPY:0.60 IEF:0.25")
    assert "UNABLE TO ANALYZE - Weights must sum to 1" in capsys.readouterr().out
    service.get_price_history.assert_not_called()


@pytest.mark.parametrize("args, expected_start, expected_end", [
    ("SPY:1", None, None),
    ("SPY:1 --start_date 2022-01-01", date(2022, 1, 1), None),
    ("--end_date 2025-12-31 SPY:1", None, date(2025, 12, 31)),
    ("SPY:0.6 --start_date 2022-01-01 IEF:0.4 --end_date 2024-02-29", date(2022, 1, 1), date(2024, 2, 29)),
])
def test_analyze_argument_parser_accepts_optional_dates(args, expected_start, expected_end):
    arguments = parse_analyze_arguments(args)
    assert arguments.start_date == expected_start
    assert arguments.end_date == expected_end
    assert arguments.allocations == (["SPY:0.6", "IEF:0.4"] if "IEF" in args else ["SPY:1"])


def test_cli_passes_parsed_dates_to_analysis():
    service = MagicMock()
    cli = CLI(MagicMock(), MagicMock(), service, MagicMock())
    with patch("asset_manager.cli.cli_new.analyze") as run_analysis:
        cli.onecmd("analyze spy:0.6 IEF:0.4 --start_date 2022-01-01 --end_date 2025-12-31")
    run_analysis.assert_called_once_with(
        {"SPY": 0.6, "IEF": 0.4}, equity_service=service,
        start_date=date(2022, 1, 1), end_date=date(2025, 12, 31),
    )


@pytest.mark.parametrize("args", [
    "SPY:1 --start_date 2022-02-30", "SPY:1 --end_date 2023-02-29",
    "SPY:1 --start_date 20220101", "SPY:1 --end_date 01/01/2022",
    "SPY:1 --start_date", "SPY:1 --unknown 2022-01-01", "",
    "--start_date 2022-01-01", 'SPY:1 --start_date "2022-01-01',
])
def test_cli_invalid_analyze_flags_report_error_without_exiting_or_running(args, capsys):
    cli = CLI(MagicMock(), MagicMock(), MagicMock(), MagicMock())
    with patch("asset_manager.cli.cli_new.analyze") as run_analysis:
        cli.onecmd(f"analyze {args}")
    run_analysis.assert_not_called()
    captured = capsys.readouterr()
    assert "INVALID ANALYZE" in captured.out or "error:" in captured.err


def test_analyze_flag_help_does_not_exit_or_run_analysis(capsys):
    cli = CLI(MagicMock(), MagicMock(), MagicMock(), MagicMock())
    with patch("asset_manager.cli.cli_new.analyze") as run_analysis:
        cli.onecmd("analyze --help")
    run_analysis.assert_not_called()
    output = capsys.readouterr().out
    assert "--start_date" in output
    assert "--end_date" in output
    assert "inclusive start" in output
    assert "defaults to today" in output


@pytest.mark.parametrize("start, end, expected_start, expected_end", [
    (date(2022, 1, 1), date(2025, 12, 31), date(2022, 1, 1), date(2025, 12, 31)),
    (date(2022, 1, 1), None, date(2022, 1, 1), date.today()),
    (None, date(2020, 2, 29), date(2015, 2, 1), date(2020, 2, 29)),
])
def test_analyze_requests_selected_date_range(start, end, expected_start, expected_end, capsys):
    service = MagicMock()
    service.get_price_history.return_value = history([100, 110, 99], expected_start)

    analyze({"A": 1}, service, start_date=start, end_date=end)

    service.get_price_history.assert_called_once_with("A", expected_start, expected_end)
    assert "Historical CAGR" in capsys.readouterr().out


@pytest.mark.parametrize("start, end", [
    (date(2025, 1, 1), date(2024, 1, 1)),
    (date(2025, 1, 1), date(2025, 1, 1)),
])
def test_analyze_rejects_invalid_date_range_before_fetching(start, end):
    service = MagicMock()
    with pytest.raises(ValueError, match="Start date must be before end date"):
        analyze({"A": 1}, service, start_date=start, end_date=end)
    service.get_price_history.assert_not_called()


def test_cli_reports_invalid_date_range_without_fetching(capsys):
    service = MagicMock()
    cli = CLI(MagicMock(), MagicMock(), service, MagicMock())

    cli.onecmd("analyze SPY:1 --start_date 2025-01-01 --end_date 2024-01-01")

    assert "UNABLE TO ANALYZE - Start date must be before end date" in capsys.readouterr().out
    service.get_price_history.assert_not_called()


def test_cli_date_flags_control_simulated_history(capsys):
    service = MagicMock()
    available = history([1, 100, 90, 90, 10], date(2022, 1, 1))
    service.get_price_history.side_effect = lambda ticker, start, end: {
        day: price for day, price in available.items() if start <= day <= end
    }
    cli = CLI(MagicMock(), MagicMock(), service, MagicMock())

    cli.onecmd("analyze SPY:1 --start_date 2022-01-02 --end_date 2022-01-04")

    service.get_price_history.assert_called_once_with("SPY", date(2022, 1, 2), date(2022, 1, 4))
    output = capsys.readouterr().out
    assert "Maximum Drawdown       -10.00%" in output
    expected_cagr = 0.9 ** (365.25 / 2) - 1
    assert f"Historical CAGR        {expected_cagr:.2%}" in output


def test_risk_contributions_match_known_result_and_align_covariance_labels():
    weights = pd.Series({"A": 0.6, "B": 0.4})
    covariance = pd.DataFrame([[0.01, -0.005], [-0.005, 0.01]], index=weights.index, columns=weights.index)
    covariance = covariance.loc[["B", "A"], ["B", "A"]]

    contributions = calculate_risk_contributions(weights, covariance * 252)

    assert list(contributions.index) == ["A", "B"]
    assert contributions["A"] == pytest.approx(6 / 7)
    assert contributions["B"] == pytest.approx(1 / 7)
    assert contributions.sum() == pytest.approx(1)


def test_annualization_does_not_change_percentage_risk_contributions():
    weights = pd.Series({"A": 0.6, "B": 0.4})
    covariance = pd.DataFrame([[0.04, 0.01], [0.01, 0.02]], index=weights.index, columns=weights.index)
    pd.testing.assert_series_equal(
        calculate_risk_contributions(weights, covariance),
        calculate_risk_contributions(weights, covariance * 252),
    )


@pytest.mark.parametrize("weights, expected", [
    ({"A": 1.0}, {"A": 1.0}),
    ({"A": 1.0, "B": 0.0}, {"A": 1.0, "B": 0.0}),
])
def test_single_or_zero_weight_risk_contribution(weights, expected):
    index = list(weights)
    covariance = pd.DataFrame(0.04, index=index, columns=index)
    contributions = calculate_risk_contributions(pd.Series(weights), covariance)
    for ticker, value in expected.items():
        assert contributions[ticker] == pytest.approx(value)


def test_negative_risk_contributions_are_preserved():
    weights = pd.Series({"A": 0.6, "B": 0.4})
    covariance = pd.DataFrame([[0.005, -0.01], [-0.01, 0.02]], index=weights.index, columns=weights.index)
    contributions = calculate_risk_contributions(weights, covariance)
    assert contributions["A"] == pytest.approx(-3)
    assert contributions["B"] == pytest.approx(4)
    assert contributions.sum() == pytest.approx(1)


@pytest.mark.parametrize("values", [[[0, 0], [0, 0]], [[1, -1], [-1, 1]]])
def test_risk_contributions_reject_zero_portfolio_volatility(values):
    weights = pd.Series({"A": 0.5, "B": 0.5})
    covariance = pd.DataFrame(values, index=weights.index, columns=weights.index)
    with pytest.raises(ValueError, match="undefined for zero volatility"):
        calculate_risk_contributions(weights, covariance)


def test_annual_covariance_uses_shared_sample_and_annualizes():
    returns = pd.DataFrame({"B": [float("nan"), 0, 0.1, -0.1], "A": [100, 0.1, -0.1, 0]})
    covariance = calculate_annual_covariance({"A": 0.6, "B": 0.4}, returns)
    expected = pd.DataFrame([[2.52, -1.26], [-1.26, 2.52]], index=["A", "B"], columns=["A", "B"])
    pd.testing.assert_frame_equal(covariance, expected)


def test_analyze_zero_volatility_keeps_output_with_unavailable_risk_contributions(capsys):
    service = MagicMock()
    service.get_price_history.return_value = history([100, 100, 100])

    analyze({"A": 1.0}, service)

    output = capsys.readouterr().out
    row = next(line for line in output.splitlines() if line.startswith("A "))
    assert row.split() == ["A", "100.00%", "0.00%", "N/A"]
    assert "Annualized Volatility  0.00%" in output


def test_analyze_calculates_covariance_once(capsys):
    service = MagicMock()
    service.get_price_history.side_effect = [history([100, 110, 99, 99]), history([100, 100, 110, 99])]
    with patch("asset_manager.analyze.calculate_annual_covariance", wraps=calculate_annual_covariance) as calculate:
        analyze({"A": 0.6, "B": 0.4}, service)
    calculate.assert_called_once()
    assert "Risk Contribution" in capsys.readouterr().out


def test_portfolio_returns_match_weight_labels_and_preserve_dates():
    dates = [date(2026, 1, 6), date(2026, 1, 7), date(2026, 1, 8)]
    returns = pd.DataFrame({"B": [0, 0.1, -0.1], "UNUSED": [1, 1, 1], "A": [0.1, -0.1, 0]}, index=dates)
    result = calculate_portfolio_returns(pd.Series({"A": 0.6, "B": 0.4}), returns)
    assert list(result.index) == dates
    assert list(result) == pytest.approx([0.06, -0.02, -0.04])


def test_portfolio_values_compound_and_include_starting_capital():
    start = date(2026, 1, 5)
    # Deliberately unordered input; compound in chronological order.
    returns = pd.Series({start + timedelta(days=2): -0.1, start + timedelta(days=1): 0.1})
    values = calculate_portfolio_values(returns, start)
    assert list(values.index) == [start, start + timedelta(days=1), start + timedelta(days=2)]
    assert list(values) == pytest.approx([100_000, 110_000, 99_000])


def test_custom_starting_capital_scales_simulated_values():
    start = date(2026, 1, 5)
    returns = pd.Series({start + timedelta(days=1): 0.1, start + timedelta(days=2): -0.1})
    base = calculate_portfolio_values(returns, start)
    scaled = calculate_portfolio_values(returns, start, initial_value=200_000)
    pd.testing.assert_series_equal(scaled, base * 2)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1, -1.1])
def test_simulation_rejects_invalid_portfolio_returns(value):
    start = date(2026, 1, 5)
    with pytest.raises(ValueError, match="Portfolio returns must be finite"):
        calculate_portfolio_values(pd.Series({start + timedelta(days=1): value}), start)


def test_simulation_rejects_empty_returns_and_invalid_start_date():
    start = date(2026, 1, 5)
    with pytest.raises(ValueError, match="returns are required"):
        calculate_portfolio_values(pd.Series(dtype=float), start)
    with pytest.raises(ValueError, match="must precede"):
        calculate_portfolio_values(pd.Series({start: 0.1}), start)


def test_sharpe_uses_arithmetic_mean_and_sample_deviation():
    returns = pd.Series([0.01, 0.02, -0.01])
    expected = (0.02 / 3) / sqrt(0.0002333333333333333) * sqrt(252)
    assert calculate_sharpe_ratio(returns) == pytest.approx(expected)


def test_sharpe_subtracts_equivalent_daily_risk_free_rate():
    returns = pd.Series([0.01, 0.02, -0.01])
    daily_rate = 1.05 ** (1 / 252) - 1
    expected = ((0.02 / 3) - daily_rate) / sqrt(0.0002333333333333333) * sqrt(252)
    assert calculate_sharpe_ratio(returns, annual_risk_free_rate=0.05) == pytest.approx(expected)


@pytest.mark.parametrize("values", [[], [0.1], [0, 0, 0], [0.1, float("nan")], [0.1, float("inf")]])
def test_sharpe_rejects_insufficient_nonfinite_or_zero_volatility_returns(values):
    with pytest.raises(ValueError):
        calculate_sharpe_ratio(pd.Series(values, dtype=float))


def test_analyze_historical_performance_uses_full_compounded_path(capsys):
    service = MagicMock()
    service.get_price_history.side_effect = [history([100, 110, 99, 99]), history([100, 100, 110, 99])]
    analyze({"A": 0.6, "B": 0.4}, service)

    output = capsys.readouterr().out
    # Weighted returns +6%, -2%, -4% give a final wealth factor of 0.997248 over three days.
    expected_cagr = 0.997248 ** (365.25 / 3) - 1
    assert f"Historical CAGR        {expected_cagr:.2%}" in output
    assert "Maximum Drawdown       -5.92%" in output
    assert float(next(line for line in output.splitlines() if line.startswith("Sharpe Ratio (Rf=0%)")).split()[-1]) == 0
    labels = ["Historical CAGR", "Annualized Volatility", "Maximum Drawdown", "Sharpe Ratio (Rf=0%)"]
    assert [output.index(label) for label in labels] == sorted(output.index(label) for label in labels)


def test_analyze_initial_loss_is_included_in_drawdown(capsys):
    service = MagicMock()
    service.get_price_history.return_value = history([100, 90, 90])

    analyze({"A": 1.0}, service)

    assert "Maximum Drawdown       -10.00%" in capsys.readouterr().out


def test_analyze_cagr_uses_actual_dates_and_shorter_history(capsys):
    start = date(2020, 1, 1)
    service = MagicMock()
    service.get_price_history.return_value = {
        start: 100, start + timedelta(days=730): 110, start + timedelta(days=1461): 121,
    }

    analyze({"A": 1.0}, service)

    assert f"Historical CAGR        {1.21 ** 0.25 - 1:.2%}" in capsys.readouterr().out


def test_analyze_zero_volatility_keeps_other_historical_metrics(capsys):
    service = MagicMock()
    service.get_price_history.return_value = history([100, 100, 100])

    analyze({"A": 1.0}, service)

    output = capsys.readouterr().out
    assert "Historical CAGR        0.00%" in output
    assert "Maximum Drawdown       0.00%" in output
    assert "Sharpe Ratio (Rf=0%)   N/A" in output


def test_analyze_does_not_silently_simulate_across_interior_missing_data(capsys):
    service = MagicMock()
    service.get_price_history.side_effect = [
        history([100, 110, 99, 100, 110, 99, 100]),
        history([100, 110, 99, float("nan"), 110, 99, 100]),
    ]

    analyze({"A": 0.5, "B": 0.5}, service)

    output = capsys.readouterr().out
    assert "Historical CAGR        N/A" in output
    assert "Maximum Drawdown       N/A" in output
    assert "Historical simulation unavailable: Missing prices inside the shared period" in output
    assert "Annualized Volatility  N/A" not in output
