from datetime import date, timedelta
from math import sqrt
from unittest.mock import MagicMock, patch

import pytest
import pandas as pd

from asset_manager.cli import CLI
from asset_manager.research import (
    align_price_histories,
    calculate_annual_return,
    calculate_annual_volatility,
    calculate_correlation_matrix,
    calculate_daily_returns,
    calculate_maximum_drawdown,
    research,
)


@pytest.mark.parametrize("days, final_price", [(1826, 200), (180, 120), (731, 80), (365, 100)])
def test_annual_return_uses_actual_available_period(days, final_price):
    start = date(2020, 1, 1)
    # Unordered data and intermediate prices should not change the CAGR.
    prices = {
        start + timedelta(days=days): final_price,
        start + timedelta(days=10): 150,
        start: 100,
    }
    expected = (final_price / 100) ** (365.25 / days) - 1
    assert calculate_annual_return(prices) == pytest.approx(expected)


@pytest.mark.parametrize("prices", [{}, {date(2020, 1, 1): 100}])
def test_annual_return_requires_two_observations(prices):
    with pytest.raises(ValueError, match="two valid"):
        calculate_annual_return(prices)


def test_annual_return_ignores_missing_and_invalid_prices():
    start = date(2020, 1, 1)
    prices = {
        start: float("nan"),
        start + timedelta(days=1): 100,
        start + timedelta(days=2): 0,
        start + timedelta(days=3): -1,
        start + timedelta(days=1462): 200,
        start + timedelta(days=1463): float("inf"),
    }
    assert calculate_annual_return(prices) == pytest.approx(2 ** 0.25 - 1)


def test_annual_volatility_uses_sample_daily_returns_in_date_order():
    # Returns are +10%, -10%, +10%; sample variance is 0.04 / 3.
    prices = {
        date(2026, 1, 8): 108.9,
        date(2026, 1, 5): 100,
        date(2026, 1, 7): 99,
        date(2026, 1, 6): 110,
    }
    assert calculate_annual_volatility(calculate_daily_returns(prices)) == pytest.approx(sqrt(0.04 / 3 * 252))


@pytest.mark.parametrize("values", [[100, 100, 100], [100, 110, 121]])
def test_constant_daily_returns_have_zero_volatility(values):
    start = date(2026, 1, 5)
    prices = {start + timedelta(days=i): value for i, value in enumerate(values)}
    assert calculate_annual_volatility(calculate_daily_returns(prices)) == pytest.approx(0, abs=1e-12)


@pytest.mark.parametrize("count", [0, 1, 2])
def test_annual_volatility_requires_two_daily_returns(count):
    start = date(2026, 1, 5)
    prices = {start + timedelta(days=i): 100 + i for i in range(count)}
    with pytest.raises(ValueError, match="two valid daily returns"):
        calculate_annual_volatility(calculate_daily_returns(prices))


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), 0, -1])
def test_volatility_does_not_bridge_invalid_prices(invalid):
    values = [100, 110, invalid, 200, 180]
    start = date(2026, 1, 5)
    prices = {start + timedelta(days=i): value for i, value in enumerate(values)}
    # Only +10% and -10% are usable; no return spans the invalid observation.
    assert calculate_annual_volatility(calculate_daily_returns(prices)) == pytest.approx(sqrt(0.02 * 252))


@pytest.mark.parametrize("values, expected", [
    ([100, 120, 90, 110], -0.25),
    ([100, 120, 90, 150, 90, 160], -0.40),
    ([100, 120, 150], 0),
    ([100, 100, 100], 0),
    ([100, 80, 60], -0.40),
    ([50, 100], 0),
    ([100, 50], -0.50),
])
def test_maximum_drawdown_tracks_peaks_in_date_order(values, expected):
    start = date(2026, 1, 5)
    # Insert in reverse order so the calculation must sort chronologically.
    prices = {start + timedelta(days=i): values[i] for i in reversed(range(len(values)))}
    assert calculate_maximum_drawdown(prices) == pytest.approx(expected)


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), float("-inf"), 0, -1])
def test_maximum_drawdown_ignores_invalid_prices(invalid):
    start = date(2026, 1, 5)
    prices = {start: 120, start + timedelta(days=1): invalid, start + timedelta(days=2): 90}
    assert calculate_maximum_drawdown(prices) == pytest.approx(-0.25)


@pytest.mark.parametrize("values", [[], [100], [float("nan"), 100, 0]])
def test_maximum_drawdown_requires_two_valid_prices(values):
    start = date(2026, 1, 5)
    prices = {start + timedelta(days=i): value for i, value in enumerate(values)}
    with pytest.raises(ValueError, match="two valid closing prices"):
        calculate_maximum_drawdown(prices)


def test_research_prints_all_statistics_with_one_price_fetch(capsys):
    service = MagicMock()
    start = date(2026, 1, 5)
    service.get_price_history.return_value = {
        start: 100, start + timedelta(days=1): 110, start + timedelta(days=2): 99,
    }

    research(["TEST"], equity_service=service)

    output = capsys.readouterr().out
    assert "Annual Volatility" in output
    assert "Max Drawdown" in output
    row = next(line for line in output.splitlines() if line.startswith("TEST"))
    assert row.split() == ["TEST", "-84.05%", "224.50%", "-10.00%"]
    service.get_price_history.assert_called_once()


def test_insufficient_volatility_history_preserves_annual_return(capsys):
    service = MagicMock()
    today = date.today()
    service.get_price_history.return_value = {today - timedelta(days=1461): 100, today: 200}

    research(["SHORT"], equity_service=service)

    output = capsys.readouterr().out
    row = next(line for line in output.splitlines() if line.startswith("SHORT ") and " - " not in line)
    assert row.split() == ["SHORT", "18.92%", "N/A", "0.00%"]


def test_research_prints_returns_and_continues_after_failed_ticker(capsys):
    service = MagicMock()
    today = date.today()
    service.get_price_history.side_effect = [
        RuntimeError("Price provider unavailable"),
        {},
        {today - timedelta(days=1461): 100, today: 200},
    ]

    research(["BAD", "EMPTY", "GOOD"], equity_service=service)

    output = capsys.readouterr().out
    assert "Annual Return" in output
    assert "BAD" in output and "N/A" in output
    assert "EMPTY" in output
    assert "GOOD" in output and "18.92%" in output
    assert "Price provider unavailable" in output
    for ticker in ("BAD", "EMPTY"):
        row = next(line for line in output.splitlines() if line.startswith(ticker + " ") and " - " not in line)
        assert row.split() == [ticker, "N/A", "N/A", "N/A"]
    _, start, end = service.get_price_history.call_args.args
    assert start.year == today.year - 5
    assert start.month == today.month
    assert start.day == 1
    assert end == today


def test_cli_research_uses_configured_equity_service(capsys):
    service = MagicMock()
    today = date.today()
    service.get_price_history.return_value = {
        today - timedelta(days=1461): 100, today: 200,
    }
    cli = CLI(MagicMock(), MagicMock(), service, MagicMock())

    cli.onecmd("research aapl, msft")

    assert [call.args[0] for call in service.get_price_history.call_args_list] == ["AAPL", "MSFT"]
    assert capsys.readouterr().out.count("18.92%") == 2


def price_history(values, start=date(2026, 1, 5)):
    return {start + timedelta(days=i): value for i, value in enumerate(values)}


def test_correlation_matrix_has_known_positive_negative_and_zero_correlations():
    histories = {
        "A": price_history([100, 150, 75, 112.5, 56.25]),
        "B": price_history([200, 300, 150, 225, 112.5]),
        "C": price_history([100, 50, 75, 37.5, 56.25]),
        "D": price_history([100, 150, 225, 112.5, 56.25]),
    }
    matrix = calculate_correlation_matrix({
        ticker: calculate_daily_returns(prices) for ticker, prices in align_price_histories(histories).items()
    })
    assert list(matrix.columns) == ["A", "B", "C", "D"]
    assert matrix.loc["A", "B"] == pytest.approx(1)
    assert matrix.loc["A", "C"] == pytest.approx(-1)
    assert matrix.loc["A", "D"] == pytest.approx(0, abs=1e-12)
    for ticker in matrix:
        assert matrix.loc[ticker, ticker] == pytest.approx(1)
    pd.testing.assert_frame_equal(matrix, matrix.T)


def test_correlation_matrix_uses_pairwise_overlap_for_shorter_histories():
    start = date(2026, 1, 5)
    histories = {
        "LONG": price_history([100, 150, 75, 112.5, 56.25], start),
        "SHORT": price_history([100, 50, 75], start + timedelta(days=2)),
        "EMPTY": {},
    }
    matrix = calculate_correlation_matrix({
        ticker: calculate_daily_returns(prices) for ticker, prices in align_price_histories(histories).items()
    })
    assert matrix.loc["LONG", "SHORT"] == pytest.approx(-1)
    assert matrix["EMPTY"].isna().all()
    assert matrix.loc["EMPTY"].isna().all()


def test_correlation_matrix_does_not_bridge_missing_trading_dates():
    start = date(2026, 1, 5)
    histories = {
        "FULL": price_history([100, 150, 75, 112.5, 56.25], start),
        "GAP": {
            start: 100,
            start + timedelta(days=2): 900,
            start + timedelta(days=3): 450,
            start + timedelta(days=4): 675,
        },
    }
    matrix = calculate_correlation_matrix({
        ticker: calculate_daily_returns(prices) for ticker, prices in align_price_histories(histories).items()
    })
    # Alignment leaves a gap, so no two-day return is calculated ending on day 2.
    assert matrix.loc["FULL", "GAP"] == pytest.approx(-1)


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), 0, -1])
def test_correlation_matrix_skips_return_pairs_touching_invalid_prices(invalid):
    histories = {
        "A": price_history([100, 150, invalid, 100, 50, 75]),
        "B": price_history([100, 50, 25, 100, 150, 75]),
    }
    matrix = calculate_correlation_matrix({
        ticker: calculate_daily_returns(prices) for ticker, prices in align_price_histories(histories).items()
    })
    assert matrix.loc["A", "B"] == pytest.approx(-1)


@pytest.mark.parametrize("other", [
    {},
    price_history([100]),
    price_history([100, 150]),
    price_history([100, 150, 75], date(2025, 1, 5)),
    price_history([100, 100, 100]),
])
def test_correlation_matrix_marks_insufficient_or_constant_overlap_unavailable(other):
    matrix = calculate_correlation_matrix({
        ticker: calculate_daily_returns(prices)
        for ticker, prices in align_price_histories({"A": price_history([100, 150, 75]), "OTHER": other}).items()
    })
    assert pd.isna(matrix.loc["A", "OTHER"])


def test_research_prints_correlation_matrix_without_extra_fetches(capsys):
    service = MagicMock()
    service.get_price_history.side_effect = [
        price_history([100, 150, 75]),
        RuntimeError("Unavailable"),
        price_history([100, 50, 75]),
    ]

    research(["a", "BAD", "C", "A"], service)

    output = capsys.readouterr().out
    matrix_output = output.split("Correlation Matrix", 1)[1]
    assert service.get_price_history.call_count == 3
    assert "Ticker" in matrix_output
    lines = matrix_output.splitlines()
    assert next(line for line in lines if line.startswith("A ")).split() == ["A", "1.00", "N/A", "-1.00"]
    assert next(line for line in lines if line.startswith("BAD ")).split() == ["BAD", "N/A", "N/A", "N/A"]
    assert next(line for line in lines if line.startswith("C ")).split() == ["C", "-1.00", "N/A", "1.00"]


def test_research_prints_matrix_when_all_tickers_fail(capsys):
    service = MagicMock()
    service.get_price_history.side_effect = RuntimeError("Unavailable")

    research(["BAD", "OTHER"], service)

    output = capsys.readouterr().out.split("Correlation Matrix", 1)[1]
    assert next(line for line in output.splitlines() if line.startswith("BAD ")).split() == ["BAD", "N/A", "N/A"]


def test_daily_returns_public_function_preserves_dates_and_skips_invalid_pairs():
    start = date(2026, 1, 5)
    prices = price_history([100, 150, float("nan"), 100, 50], start)
    returns = calculate_daily_returns(dict(reversed(list(prices.items()))))
    assert returns == {
        start + timedelta(days=1): 0.5,
        start + timedelta(days=4): -0.5,
    }


def test_alignment_preserves_union_of_dates_and_skips_both_returns_touching_a_gap():
    start = date(2026, 1, 5)
    histories = {
        "FULL": price_history([100, 110, 121, 133.1], start),
        "GAP": {start: 100, start + timedelta(days=2): 105, start + timedelta(days=3): 106},
        "EMPTY": {},
    }
    aligned = align_price_histories(histories)

    assert list(aligned["GAP"]) == [start + timedelta(days=i) for i in range(4)]
    assert pd.isna(aligned["GAP"][start + timedelta(days=1)])
    assert all(pd.isna(price) for price in aligned["EMPTY"].values())
    assert calculate_daily_returns(aligned["GAP"]) == {
        start + timedelta(days=3): pytest.approx(106 / 105 - 1),
    }
    assert len(calculate_daily_returns(aligned["FULL"])) == 3
    assert len(histories["GAP"]) == 3  # Alignment does not mutate the original prices.


def test_alignment_does_not_insert_unobserved_weekend_dates():
    friday, monday, tuesday = date(2026, 1, 9), date(2026, 1, 12), date(2026, 1, 13)
    aligned = align_price_histories({"A": {tuesday: 121, friday: 100, monday: 110}})
    assert list(aligned["A"]) == [friday, monday, tuesday]
    assert calculate_daily_returns(aligned["A"]) == {
        monday: pytest.approx(0.1), tuesday: pytest.approx(0.1),
    }


def test_research_aligns_missing_prices_before_calculating_correlations(capsys):
    start = date(2026, 1, 5)
    service = MagicMock()
    service.get_price_history.side_effect = [
        price_history([100, 150, 75, 112.5, 56.25], start),
        {start: 100, start + timedelta(days=2): 900,
         start + timedelta(days=3): 450, start + timedelta(days=4): 675},
    ]

    research(["FULL", "GAP"], service)

    matrix_output = capsys.readouterr().out.split("Correlation Matrix")[1]
    row = next(line for line in matrix_output.splitlines() if line.startswith("FULL "))
    assert row.split() == ["FULL", "1.00", "-1.00"]
    assert service.get_price_history.call_count == 2


def test_research_calculates_returns_once_per_successful_unique_ticker(capsys):
    service = MagicMock()
    service.get_price_history.side_effect = [
        price_history([100, 150, 75]),
        RuntimeError("Unavailable"),
        price_history([100, 50, 75]),
    ]
    with patch("asset_manager.research.calculate_daily_returns", wraps=calculate_daily_returns) as calculate:
        research(["A", "BAD", "B", "A"], service)

    assert calculate.call_count == 2
    output = capsys.readouterr().out
    assert "1122.50%" in output  # expected annual volatility
    assert "-1.00" in output.split("Correlation Matrix")[1]


@pytest.mark.parametrize("tickers", [["A"], ["a", "A"]])
def test_research_skips_correlation_matrix_for_one_unique_ticker(capsys, tickers):
    service = MagicMock()
    service.get_price_history.return_value = price_history([100, 150, 75])

    with patch("asset_manager.research.calculate_correlation_matrix") as calculate:
        research(tickers, service)

    output = capsys.readouterr().out
    assert "Annual Return" in output
    assert "1122.50%" in output
    assert "Correlation Matrix" not in output
    calculate.assert_not_called()
    service.get_price_history.assert_called_once()


def test_research_single_failed_ticker_still_reports_error(capsys):
    service = MagicMock()
    service.get_price_history.side_effect = RuntimeError("Unavailable")

    research(["BAD"], service)

    output = capsys.readouterr().out
    assert "Correlation Matrix" not in output
    assert "BAD: Unavailable" in output
    assert "N/A" in output
