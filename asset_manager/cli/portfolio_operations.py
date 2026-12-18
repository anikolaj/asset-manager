from copy import deepcopy
from datetime import datetime
from math import isfinite

from asset_manager.cli import pnl
from asset_manager.database.entities import CashFlow, CashFlowOperation, Equity, Lot, Portfolio, Trade
from asset_manager.equity_service import EquityService
from asset_manager.database import Database


# method handles trading the equity in the portfolio and saving to database
def trade_equity(
    portfolio: Portfolio,
    ticker: str,
    shares: float,
    db: Database,
    equity_service: EquityService,
) -> None:
    # Negative shares represent sells; reject invalid orders before requesting quotes.
    if not isfinite(shares) or shares == 0:
        raise ValueError("trade quantity must be nonzero and finite")
    ticker = ticker.strip().upper()
    if not ticker:
        raise ValueError("ticker must not be empty")

    equity = next((eq for eq in portfolio.equities if eq.ticker == ticker), None)
    resulting_shares = (equity.shares if equity is not None else 0) + shares
    if not isfinite(resulting_shares):
        raise ValueError("resulting share quantity must be finite")
    # Temporarily block opening or increasing shorts; buys can still cover existing shorts.
    if shares < 0 and resulting_shares < 0:
        raise ValueError("short selling is temporarily disabled")

    now = datetime.now()
    price, previous_day_price = equity_service.get_equity_prices(ticker)
    if not isfinite(price) or price <= 0:
        raise ValueError("trade price must be positive and finite")
    if not isfinite(previous_day_price) or previous_day_price <= 0:
        raise ValueError("previous day price must be positive and finite")

    # Validate computed values as well, since finite inputs can overflow when combined.
    trade_value = price * shares
    if not isfinite(trade_value):
        raise ValueError("trade value must be finite")

    new_cash = portfolio.cash - trade_value
    if not isfinite(portfolio.cash) or not isfinite(new_cash):
        raise ValueError("resulting cash balance must be finite")

    if trade_value > portfolio.cash:
        raise ValueError("cash balance is too low to purchase this block of assets")

    if equity is None:
        year_start_price = equity_service.get_equity_year_start_price(ticker)
        if not isfinite(year_start_price) or year_start_price <= 0:
            raise ValueError("year start price must be positive and finite")

    # Isolate all mutations, including nested lots and realized PnL, until the save succeeds.
    updated = deepcopy(portfolio)
    equity = next((eq for eq in updated.equities if eq.ticker == ticker), None)
    if equity is None:
        # add equity to the portfolio if not found
        updated.equities.append(
            Equity(
                ticker=ticker,
                shares=shares,
                price=price,
                previous_day_price=previous_day_price,
                year_start_price=year_start_price,
                lots=[Lot(shares=shares, price=price, execution_time=now)],
            )
        )
    else:
        # update equity shares
        equity.shares += shares
        equity.price = price

        # calculation for PnL
        pnl.calculate_pnl(shares, price, equity, updated)

        # if equity shares are zero, remove from portfolio
        if equity.shares == 0:
            updated.equities.remove(equity)

    updated.trades.append(
        Trade(ticker=ticker, price=price, shares=shares, execution_time=now)
    )
    updated.cash = round(new_cash, 2)

    _save_and_commit(portfolio, updated, db)

    print(f"successfully added {ticker} to portfolio = {portfolio.name}")


# method handles depositing amount into portfolio cash balance
def deposit(portfolio: Portfolio, deposit_amount: float, db: Database) -> None:
    if not isfinite(deposit_amount) or deposit_amount <= 0:
        raise ValueError("deposit amount must be positive and finite")

    new_cash = portfolio.cash + deposit_amount
    if not isfinite(portfolio.cash) or not isfinite(new_cash):
        raise ValueError("resulting cash balance must be finite")

    updated = deepcopy(portfolio)
    updated.cash = new_cash
    updated.cash_flows.append(
        CashFlow(
            amount=deposit_amount,
            timestamp=datetime.now(),
            operation=CashFlowOperation.DEPOSIT,
        )
    )
    _save_and_commit(portfolio, updated, db)


def _save_and_commit(portfolio: Portfolio, updated: Portfolio, db: Database) -> None:
    """Publish a completed working copy only after persistence succeeds."""
    db.save_portfolio(updated)
    portfolio.__dict__.update(updated.__dict__)
