"""Research statistics calculated from adjusted price history."""

from datetime import date
from math import isfinite, sqrt
from statistics import stdev

import pandas as pd
from tabulate import tabulate

from asset_manager.equity_service import EquityService


def calculate_annual_return(prices: dict[date, float]) -> float:
    """Calculate CAGR over the actual elapsed years of available prices."""
    observations = sorted(
        (day, price) for day, price in prices.items()
        if isfinite(price) and price > 0
    )
    if len(observations) < 2:
        raise ValueError("At least two valid closing prices are required")

    start_date, start_price = observations[0]
    end_date, end_price = observations[-1]
    years = (end_date - start_date).days / 365.25
    annual_return = (end_price / start_price) ** (1 / years) - 1

    if not isfinite(annual_return):
        raise ValueError("Annual return could not be calculated")

    return annual_return


def align_price_histories(price_histories: dict[str, dict[date, float]]) -> dict[str, dict[date, float]]:
    """Align prices on the union of observed dates, leaving missing or invalid prices as NaN."""
    prices = pd.DataFrame({
        ticker: pd.Series(history, dtype=float)
        for ticker, history in price_histories.items()
    }).sort_index()
    prices = prices.replace([float("inf"), float("-inf")], float("nan"))
    prices = prices.where(prices > 0)
    return {ticker: prices[ticker].to_dict() for ticker in prices}


def calculate_daily_returns(prices: dict[date, float]) -> dict[date, float]:
    """Key returns by the ending date, skipping pairs with missing or invalid prices.

    Align price histories first when comparing returns across tickers.
    """
    observations = sorted(prices.items())
    returns = {}
    for i in range(1, len(observations)):
        current_date, current_price = observations[i]
        _, previous_price = observations[i - 1]

        if not (isfinite(previous_price) and previous_price > 0 and isfinite(current_price) and current_price > 0):
            continue

        daily_return = current_price / previous_price - 1
        if isfinite(daily_return):
            returns[current_date] = daily_return

    return returns


def calculate_annual_volatility(returns: dict[date, float]) -> float:
    """Annualize the sample volatility of precomputed returns using 252 trading days."""
    if len(returns) < 2:
        raise ValueError("At least two valid daily returns are required")

    volatility = stdev(returns.values()) * sqrt(252)
    if not isfinite(volatility):
        raise ValueError("Annual volatility could not be calculated")

    return volatility


def calculate_maximum_drawdown(prices: dict[date, float]) -> float:
    """Return the worst peak-to-subsequent-low decline as a negative fraction."""
    observations = [
        price for _, price in sorted(prices.items())
        if isfinite(price) and price > 0
    ]
    if len(observations) < 2:
        raise ValueError("At least two valid closing prices are required")

    peak = observations[0]
    maximum_drawdown = 0.0
    for current_price in observations:
        peak = max(peak, current_price)
        drawdown = current_price / peak - 1
        maximum_drawdown = min(maximum_drawdown, drawdown)

    return maximum_drawdown


def calculate_correlation_matrix(returns_by_ticker: dict[str, dict[date, float]]) -> pd.DataFrame:
    """Calculate Pearson correlations from returns computed on a shared price date index.

    At least two shared returns are required. Constant returns and insufficient
    overlap yield NaN, including on the diagonal when a ticker has no variation.
    """
    returns = pd.DataFrame({
        ticker: pd.Series(returns, dtype=float)
        for ticker, returns in returns_by_ticker.items()
    })
    return returns.corr(method="pearson", min_periods=2)


def research(tickers: list[str], equity_service: EquityService) -> None:
    """Print statistics and return correlations from approximately five years of adjusted daily prices."""
    # Stop early when no tickers were supplied.
    if not tickers:
        print("No tickers provided.")
        return

    # Normalize ticker names and remove duplicates while preserving their order.
    tickers = list(dict.fromkeys(ticker.strip().upper() for ticker in tickers))

    # Start on the first of the current month five years ago.
    today = date.today()
    start_date = date(today.year - 5, today.month, 1)

    # Fetch every history before aligning dates across tickers.
    rows: list[list[str]] = []
    errors: list[str] = []
    price_histories: dict[str, dict[date, float]] = {}
    failed_tickers: set[str] = set()

    for ticker in tickers:
        # Keep failed tickers in the matrix and fetch each ticker's prices once.
        price_histories[ticker] = {}
        try:
            price_histories[ticker] = equity_service.get_price_history(ticker, start_date, today)
        except Exception as error:
            errors.append(f"{ticker}: {error}")
            failed_tickers.add(ticker)

    # Preserve gaps on a shared date index instead of filling or dropping missing prices.
    price_histories = align_price_histories(price_histories)
    returns_by_ticker: dict[str, dict[date, float]] = {}
    for ticker in tickers:
        returns_by_ticker[ticker] = {}
        if ticker in failed_tickers:
            rows.append([ticker, "N/A", "N/A", "N/A"])
            continue

        # Calculate returns once for use by both volatility and correlation.
        prices = price_histories[ticker]
        returns = calculate_daily_returns(prices)
        returns_by_ticker[ticker] = returns

        # Calculate each statistic independently so one failure does not hide the others.
        row = [ticker]
        for name, calculate, data in (
            ("Annual Return", calculate_annual_return, prices),
            ("Annual Volatility", calculate_annual_volatility, returns),
            ("Max Drawdown", calculate_maximum_drawdown, prices),
        ):
            try:
                row.append(f"{calculate(data):.2%}")
            except Exception as error:
                row.append("N/A")
                errors.append(f"{ticker} - {name}: {error}")
        rows.append(row)

    # Print the per-ticker statistics as percentages in a table.
    print(tabulate(
        rows,
        headers=["Ticker", "Annual Return", "Annual Volatility", "Max Drawdown"],
        tablefmt="simple",
        colalign=("left", "right", "right", "right"),
        disable_numparse=True,
    ))

    # Only compare correlations when at least two unique tickers were supplied.
    if len(tickers) > 1:
        # Correlate matching return dates after aligning the underlying price periods.
        correlations = calculate_correlation_matrix(returns_by_ticker)

        # Format correlation values to two decimals, using N/A for undefined results.
        matrix_rows = []
        for ticker in tickers:
            row = [ticker]
            for other_ticker in tickers:
                value = correlations.loc[ticker, other_ticker]
                row.append(f"{value:.2f}" if isfinite(value) else "N/A")
            matrix_rows.append(row)

        # Print the matrix with tickers labeling both rows and columns.
        print("\nCorrelation Matrix")
        print(tabulate(
            matrix_rows,
            headers=["Ticker", *tickers],
            tablefmt="simple",
            colalign=("left", *("right" for _ in tickers)),
            disable_numparse=True,
        ))

    # Show any data or calculation errors after the tables.
    for error in errors:
        print(error)
