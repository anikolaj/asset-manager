"""Analyze theoretical portfolios using fixed target weights and shared daily returns."""

from datetime import date
from math import isclose, isfinite, sqrt

import pandas as pd
from tabulate import tabulate

from asset_manager.equity_service import EquityService
from asset_manager.research import (
    align_price_histories,
    calculate_annual_return,
    calculate_annual_volatility,
    calculate_daily_returns,
    calculate_maximum_drawdown,
)


def validate_weights(weights: dict[str, float]) -> None:
    """Require a fully allocated portfolio with finite, nonnegative weights."""
    if not weights:
        raise ValueError("At least one ticker and weight are required")
    if any(not isfinite(weight) or weight < 0 for weight in weights.values()):
        raise ValueError("Weights must be finite and nonnegative")
    if not isclose(sum(weights.values()), 1.0, rel_tol=0, abs_tol=1e-9):
        raise ValueError("Weights must sum to 1")


def calculate_annual_covariance(weights: dict[str, float], returns: pd.DataFrame) -> pd.DataFrame:
    """Calculate annualized sample covariance on dates valid for every holding."""
    if any(ticker not in returns.columns for ticker in weights):
        raise ValueError("Returns are required for every ticker")

    # Keep one shared sample and match the covariance labels to the weight labels.
    returns = returns.loc[:, list(weights)].replace([float("inf"), float("-inf")], float("nan")).dropna()
    if len(returns) < 2:
        raise ValueError("At least two shared daily returns are required for all tickers")

    return returns.cov(ddof=1) * 252


def calculate_portfolio_volatility(weights: pd.Series, covariance: pd.DataFrame) -> float:
    """Calculate volatility from a covariance matrix with the desired time scale."""
    variance = float(weights @ covariance @ weights)
    if not isfinite(variance) or (variance < 0 and not isclose(variance, 0, abs_tol=1e-12)):
        raise ValueError("Portfolio variance could not be calculated")

    # A theoretically zero variance can be slightly negative due to floating-point rounding.
    return sqrt(max(variance, 0.0))


def calculate_portfolio_annual_volatility(weights: dict[str, float], returns: pd.DataFrame) -> float:
    """Calculate sqrt(252 * w.T * sample_covariance * w); callers validate weights."""
    covariance = calculate_annual_covariance(weights, returns)
    return calculate_portfolio_volatility(pd.Series(weights, dtype=float), covariance)


def calculate_risk_contributions(weights: pd.Series, covariance: pd.DataFrame) -> pd.Series:
    """Return each ticker's fractional share of portfolio volatility, summing to one.

    Callers validate weights. Daily or annualized covariance gives the same fractions.
    Negative contributions are possible for holdings that reduce portfolio risk.
    """
    # Select the holdings' rows and columns from a potentially larger covariance matrix, in weight order.
    covariance = covariance.loc[weights.index, weights.index]

    portfolio_volatility = calculate_portfolio_volatility(weights, covariance)
    if portfolio_volatility == 0:
        raise ValueError("Risk contributions undefined for zero volatility")

    marginal_risk = covariance @ weights / portfolio_volatility
    risk_contributions = weights * marginal_risk
    return risk_contributions / portfolio_volatility


def calculate_portfolio_returns(weights: pd.Series, returns: pd.DataFrame) -> pd.Series:
    """Calculate fixed-weight daily portfolio returns; callers validate weights and align dates."""
    returns = returns.loc[:, weights.index]
    return returns @ weights


def calculate_portfolio_values(
    portfolio_returns: pd.Series, start_date: date, initial_value: float = 100_000,
) -> pd.Series:
    """Compound returns and prepend the initial value on the first holding period's start date."""
    portfolio_returns = portfolio_returns.sort_index()

    if portfolio_returns.empty:
        raise ValueError("Portfolio returns are required for historical simulation")
    if start_date >= portfolio_returns.index[0]:
        raise ValueError("Simulation start date must precede the first return date")
    if not isfinite(initial_value) or initial_value <= 0:
        raise ValueError("Initial portfolio value must be positive and finite")
    if any(not isfinite(value) or value <= -1 for value in portfolio_returns):
        raise ValueError("Portfolio returns must be finite and greater than -100%")

    portfolio_values = initial_value * (1 + portfolio_returns).cumprod()
    if not all(isfinite(value) and value > 0 for value in portfolio_values):
        raise ValueError("Simulated portfolio values must be positive and finite")

    return pd.concat(
        [pd.Series([initial_value], index=[start_date]), portfolio_values],
        verify_integrity=True,
    )


def calculate_sharpe_ratio(portfolio_returns: pd.Series, annual_risk_free_rate: float = 0.0) -> float:
    """Annualize mean daily excess return / sample standard deviation, assuming 252 trading days."""
    if not isfinite(annual_risk_free_rate) or annual_risk_free_rate <= -1:
        raise ValueError("Annual risk-free rate must be finite and greater than -100%")
    if len(portfolio_returns) < 2 or not all(isfinite(value) for value in portfolio_returns):
        raise ValueError("At least two finite daily portfolio returns are required")

    daily_risk_free_rate = (1 + annual_risk_free_rate) ** (1 / 252) - 1

    daily_volatility = float(portfolio_returns.std(ddof=1))
    if daily_volatility == 0:
        raise ValueError("Sharpe ratio undefined for zero volatility")

    sharpe = float((portfolio_returns.mean() - daily_risk_free_rate) / daily_volatility * sqrt(252))
    if not isfinite(sharpe):
        raise ValueError("Sharpe ratio could not be calculated")

    return sharpe


def analyze(
    weights: dict[str, float],
    equity_service: EquityService,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
) -> None:
    """Simulate a daily-rebalanced portfolio without costs, using one shared return sample and 0% risk-free rate."""
    # An end-only request uses approximately five years ending on the supplied date.
    if end_date is None:
        end_date = date.today()
    if start_date is None:
        start_date = date(end_date.year - 5, end_date.month, 1)
    if start_date >= end_date:
        raise ValueError("Start date must be before end date")

    # Validate weights before retrieving price histories.
    validate_weights(weights)

    # Fetch each holding once; unavailable holdings must not change the requested allocation.
    price_histories = {}
    for ticker in weights:
        try:
            prices = equity_service.get_price_history(ticker, start_date, end_date)
        except Exception as error:
            raise ValueError(f"Unable to retrieve price history for {ticker}: {error}") from error
        if not prices:
            raise ValueError(f"No price history available for {ticker}")
        price_histories[ticker] = prices

    # Align prices before calculating returns so gaps cannot create mismatched return periods.
    price_histories = align_price_histories(price_histories)
    all_returns = pd.DataFrame({
        ticker: pd.Series(calculate_daily_returns(prices), dtype=float)
        for ticker, prices in price_histories.items()
    }).sort_index()
    returns = all_returns.dropna()

    # Reuse annualized covariance for both portfolio volatility and risk contributions.
    covariance = calculate_annual_covariance(weights, returns)
    weight_vector = pd.Series(weights, dtype=float)
    portfolio_volatility = calculate_portfolio_volatility(weight_vector, covariance)
    if portfolio_volatility > 0:
        risk_contributions = calculate_risk_contributions(weight_vector, covariance)
    else:
        # Percentage contributions are undefined at zero risk; retain the volatility output.
        risk_contributions = pd.Series(float("nan"), index=weight_vector.index)

    # Compound fixed-weight daily returns, retaining the initial capital for CAGR and drawdown.
    portfolio_returns = calculate_portfolio_returns(weight_vector, returns)
    simulation_error = None
    try:
        # Skipping interior return gaps would create a misleading historical value curve.
        if all_returns.loc[returns.index[0]:returns.index[-1]].isna().any().any():
            raise ValueError("Missing prices inside the shared period prevent a continuous historical simulation")

        price_dates = sorted(next(iter(price_histories.values())))
        simulation_start = price_dates[price_dates.index(returns.index[0]) - 1]

        portfolio_values = calculate_portfolio_values(portfolio_returns, simulation_start)

        historical_cagr = f"{calculate_annual_return(portfolio_values.to_dict()):.2%}"
        maximum_drawdown = f"{calculate_maximum_drawdown(portfolio_values.to_dict()):.2%}"
    except ValueError as error:
        historical_cagr = maximum_drawdown = "N/A"
        simulation_error = str(error)

    # Sharpe uses mean daily returns, rather than CAGR, and a zero risk-free rate by default.
    try:
        sharpe_ratio = f"{calculate_sharpe_ratio(portfolio_returns):.2f}"
    except ValueError:
        sharpe_ratio = "N/A"

    # Use the common sample for individual volatility as well as the portfolio covariance.
    print(tabulate(
        [
            (
                ticker,
                f"{weight:.2%}",
                f"{calculate_annual_volatility(returns[ticker].to_dict()):.2%}",
                f"{risk_contributions[ticker]:.2%}" if isfinite(risk_contributions[ticker]) else "N/A",
            )
            for ticker, weight in weights.items()
        ],
        headers=["Ticker", "Weight", "Annual Volatility", "Risk Contribution"],
        tablefmt="simple",
        colalign=("left", "right", "right", "right"),
        disable_numparse=True,
    ))
    print("\nPortfolio Analysis")
    print("-" * 32)
    print(f"Historical CAGR        {historical_cagr}")
    print(f"Annualized Volatility  {portfolio_volatility:.2%}")
    print(f"Maximum Drawdown       {maximum_drawdown}")
    print(f"Sharpe Ratio (Rf=0%)   {sharpe_ratio}")
    if simulation_error:
        print(f"Historical simulation unavailable: {simulation_error}")
