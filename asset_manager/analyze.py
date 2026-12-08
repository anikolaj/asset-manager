"""Analyze theoretical portfolios using fixed target weights and shared daily returns."""

from datetime import date
from math import isclose, isfinite, sqrt

import pandas as pd
from tabulate import tabulate

from asset_manager.equity_service import EquityService
from asset_manager.research import align_price_histories, calculate_annual_volatility, calculate_daily_returns


def validate_weights(weights: dict[str, float]) -> None:
    """Require a fully allocated portfolio with finite, nonnegative weights."""
    if not weights:
        raise ValueError("At least one ticker and weight are required")
    if any(not isfinite(weight) or weight < 0 for weight in weights.values()):
        raise ValueError("Weights must be finite and nonnegative")
    if not isclose(sum(weights.values()), 1.0, rel_tol=0, abs_tol=1e-9):
        raise ValueError("Weights must sum to 1")


def calculate_portfolio_annual_volatility(weights: dict[str, float], returns: pd.DataFrame) -> float:
    """Calculate sqrt(252 * w.T * sample_covariance * w) on a common return sample."""
    if any(ticker not in returns.columns for ticker in weights):
        raise ValueError("Returns are required for every ticker")

    # Keep one shared sample and match the covariance labels to the weight labels.
    returns = returns.loc[:, list(weights)].replace([float("inf"), float("-inf")], float("nan")).dropna()
    if len(returns) < 2:
        raise ValueError("At least two shared daily returns are required for all tickers")
    covariance = returns.cov(ddof=1)
    weight_vector = pd.Series(weights, dtype=float)
    variance = float(weight_vector @ covariance @ weight_vector)
    if not isfinite(variance) or (variance < 0 and not isclose(variance, 0, abs_tol=1e-12)):
        raise ValueError("Portfolio variance could not be calculated")

    # A theoretically zero variance can be slightly negative due to floating-point rounding.
    return sqrt(252 * max(variance, 0.0))


def analyze(weights: dict[str, float], equity_service: EquityService) -> None:
    """Print asset and portfolio annual volatility using the same overlapping daily returns."""
    validate_weights(weights)
    today = date.today()
    start_date = date(today.year - 5, today.month, 1)

    # Fetch each holding once; unavailable holdings must not change the requested allocation.
    price_histories = {}
    for ticker in weights:
        try:
            prices = equity_service.get_price_history(ticker, start_date, today)
        except Exception as error:
            raise ValueError(f"Unable to retrieve price history for {ticker}: {error}") from error
        if not prices:
            raise ValueError(f"No price history available for {ticker}")
        price_histories[ticker] = prices

    # Align prices before calculating returns so gaps cannot create mismatched return periods.
    price_histories = align_price_histories(price_histories)
    returns = pd.DataFrame({
        ticker: pd.Series(calculate_daily_returns(prices), dtype=float)
        for ticker, prices in price_histories.items()
    }).sort_index().dropna()
    portfolio_volatility = calculate_portfolio_annual_volatility(weights, returns)

    # Use the common sample for individual volatility as well as the portfolio covariance.
    print(tabulate(
        [
            (ticker, f"{weight:.2%}", f"{calculate_annual_volatility(returns[ticker].to_dict()):.2%}")
            for ticker, weight in weights.items()
        ],
        headers=["Ticker", "Weight", "Annual Volatility"],
        tablefmt="simple",
        colalign=("left", "right", "right"),
        disable_numparse=True,
    ))
    print("\nPortfolio Analysis")
    print("-" * 32)
    print(f"Annualized Volatility  {portfolio_volatility:.2%}")
