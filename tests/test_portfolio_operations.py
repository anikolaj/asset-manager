from copy import deepcopy
from datetime import datetime
from unittest.mock import MagicMock

import pytest
from bson import ObjectId

from asset_manager.cli import CLI
from asset_manager.cli.portfolio_operations import deposit, trade_equity
from asset_manager.database.entities import Equity, Lot, Portfolio, Valuation


@pytest.fixture
def portfolio():
    return Portfolio(
        id=ObjectId(), name="validation", value=1000, cash=1000, equities=[], trades=[],
        valuation=Valuation(1000, 0, 0, 0, 1000, 2026),
    )


@pytest.fixture
def service():
    quotes = MagicMock()
    quotes.get_equity_prices.return_value = (10, 9)
    quotes.get_equity_year_start_price.return_value = 8
    return quotes


def add_holding(portfolio, shares=5):
    portfolio.equities.append(Equity(
        ticker="ABC", shares=shares, price=10, previous_day_price=9, year_start_price=8,
        lots=[Lot(shares=shares, price=8, execution_time=datetime(2026, 1, 1))],
    ))


@pytest.mark.parametrize("shares", [0, float("nan"), float("inf"), float("-inf")])
def test_invalid_trade_quantity_never_fetches_or_mutates(portfolio, service, shares):
    add_holding(portfolio)
    before = deepcopy(portfolio.to_dict())
    db = MagicMock()
    with pytest.raises(ValueError, match="quantity"):
        trade_equity(portfolio, "ABC", shares, db, service)
    assert portfolio.to_dict() == before
    service.get_equity_prices.assert_not_called()
    db.save_portfolio.assert_not_called()


@pytest.mark.parametrize("invalid", [0, -1, float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("field", ["price", "previous_day_price", "year_start_price"])
def test_invalid_required_price_never_mutates_new_position(portfolio, service, invalid, field):
    if field == "year_start_price":
        service.get_equity_year_start_price.return_value = invalid
    else:
        service.get_equity_prices.return_value = (invalid, 9) if field == "price" else (10, invalid)
    before = deepcopy(portfolio.to_dict())
    db = MagicMock()
    with pytest.raises(ValueError, match="price"):
        trade_equity(portfolio, "ABC", 1, db, service)
    assert portfolio.to_dict() == before
    db.save_portfolio.assert_not_called()


@pytest.mark.parametrize("price, previous", [(0, 9), (-1, 9), (float("nan"), 9), (float("inf"), 9), (10, 0)])
@pytest.mark.parametrize("shares", [1, -1])
def test_invalid_quote_preserves_existing_shares_lots_and_pnl(portfolio, service, price, previous, shares):
    add_holding(portfolio)
    service.get_equity_prices.return_value = (price, previous)
    before = deepcopy(portfolio.to_dict())
    db = MagicMock()
    with pytest.raises(ValueError, match="price"):
        trade_equity(portfolio, "ABC", shares, db, service)
    assert portfolio.to_dict() == before
    db.save_portfolio.assert_not_called()


def test_valid_buy_updates_cash_position_lot_and_trade(portfolio, service):
    shares = 1
    db = MagicMock()
    trade_equity(portfolio, "abc", shares, db, service)
    assert portfolio.cash == 1000 - 10 * shares
    assert portfolio.equities[0].ticker == "ABC"
    assert portfolio.equities[0].shares == shares
    assert portfolio.equities[0].lots[0].shares == shares
    assert portfolio.trades[0].shares == shares
    assert portfolio.trades[0].price == 10
    db.save_portfolio.assert_called_once_with(portfolio)


@pytest.mark.parametrize("shares, expected_pnl", [(1, 0), (-1, 2)])
def test_valid_trade_updates_existing_holding_and_pnl(portfolio, service, shares, expected_pnl):
    add_holding(portfolio)
    db = MagicMock()
    trade_equity(portfolio, "ABC", shares, db, service)
    assert portfolio.equities[0].shares == 5 + shares
    assert sum(lot.shares for lot in portfolio.equities[0].lots) == 5 + shares
    assert portfolio.cash == 1000 - 10 * shares
    assert portfolio.valuation.realized_pnl == expected_pnl
    db.save_portfolio.assert_called_once_with(portfolio)


@pytest.mark.parametrize("operation", ["buy", "sell"])
def test_cli_invalid_quote_reports_error_without_mutating_or_analyzing(portfolio, service, operation, capsys):
    add_holding(portfolio)
    before = deepcopy(portfolio.to_dict())
    service.get_equity_prices.return_value = (float("nan"), 9)
    db = MagicMock()
    analyzer = MagicMock(portfolio=portfolio)
    cli = CLI(analyzer, db, service, MagicMock())

    cli.onecmd(f"{operation} ABC 1")

    assert f"INVALID {operation.upper()}" in capsys.readouterr().out
    assert portfolio.to_dict() == before
    db.save_portfolio.assert_not_called()
    analyzer.analyze.assert_not_called()


def test_insufficient_cash_does_not_mutate(portfolio, service):
    before = deepcopy(portfolio.to_dict())
    db = MagicMock()
    with pytest.raises(ValueError, match="cash balance is too low"):
        trade_equity(portfolio, "ABC", 101, db, service)
    assert portfolio.to_dict() == before
    db.save_portfolio.assert_not_called()


def test_trade_value_overflow_does_not_mutate(portfolio, service):
    service.get_equity_prices.return_value = (1e308, 9)
    before = deepcopy(portfolio.to_dict())
    db = MagicMock()
    with pytest.raises(ValueError, match="trade value"):
        trade_equity(portfolio, "ABC", 1e308, db, service)
    assert portfolio.to_dict() == before
    db.save_portfolio.assert_not_called()


def test_resulting_cash_overflow_does_not_mutate(portfolio, service):
    add_holding(portfolio, shares=1)
    portfolio.cash = 1e308
    service.get_equity_prices.return_value = (1e308, 9)
    before = deepcopy(portfolio.to_dict())
    db = MagicMock()
    with pytest.raises(ValueError, match="cash balance"):
        trade_equity(portfolio, "ABC", -1, db, service)
    assert portfolio.to_dict() == before
    db.save_portfolio.assert_not_called()


def test_resulting_share_overflow_does_not_mutate(portfolio, service):
    add_holding(portfolio, shares=1e308)
    portfolio.cash = 1e308
    service.get_equity_prices.return_value = (0.1, 0.1)
    before = deepcopy(portfolio.to_dict())
    db = MagicMock()
    with pytest.raises(ValueError, match="share quantity"):
        trade_equity(portfolio, "ABC", 1e308, db, service)
    assert portfolio.to_dict() == before
    db.save_portfolio.assert_not_called()


def test_deposit_balance_overflow_does_not_record_cash_flow(portfolio):
    portfolio.cash = 1e308
    before = deepcopy(portfolio.to_dict())
    db = MagicMock()
    with pytest.raises(ValueError, match="cash balance"):
        deposit(portfolio, 1e308, db)
    assert portfolio.to_dict() == before
    db.save_portfolio.assert_not_called()


@pytest.mark.parametrize("operation", ["buy", "sell"])
@pytest.mark.parametrize("quantity", ["0", "-1", "nan", "inf", "-inf", "abc", "0.00001"])
def test_cli_invalid_quantities_do_not_fetch_mutate_or_analyze(portfolio, service, operation, quantity, capsys):
    add_holding(portfolio)
    before = deepcopy(portfolio.to_dict())
    db = MagicMock()
    analyzer = MagicMock(portfolio=portfolio)
    cli = CLI(analyzer, db, service, MagicMock())

    cli.onecmd(f"{operation} ABC {quantity}")

    assert f"INVALID {operation.upper()}" in capsys.readouterr().out
    assert portfolio.to_dict() == before
    service.get_equity_prices.assert_not_called()
    db.save_portfolio.assert_not_called()
    analyzer.analyze.assert_not_called()


@pytest.mark.parametrize("operation, shares", [("buy", 1), ("sell", -1)])
def test_cli_accepts_documented_buy_and_sell_commands(portfolio, service, operation, shares):
    if operation == "sell":
        add_holding(portfolio)
    db = MagicMock()
    analyzer = MagicMock(portfolio=portfolio)
    cli = CLI(analyzer, db, service, MagicMock())
    cli.onecmd(f"{operation} abc 1")
    assert portfolio.trades[0].shares == shares
    assert portfolio.trades[0].ticker == "ABC"
    db.save_portfolio.assert_called_once_with(portfolio)
    analyzer.analyze.assert_called_once()


@pytest.mark.parametrize("shares", [1.123456, -1.123456])
def test_sell_all_closes_exact_long_or_short_position(portfolio, service, shares):
    add_holding(portfolio, shares)
    db = MagicMock()
    cli = CLI(MagicMock(portfolio=portfolio), db, service, MagicMock())
    cli.onecmd("sell abc ALL")
    assert portfolio.equities == []
    assert portfolio.trades[0].shares == -shares
    db.save_portfolio.assert_called_once_with(portfolio)


def test_sell_all_missing_ticker_reports_error_without_mutation(portfolio, service, capsys):
    db = MagicMock()
    cli = CLI(MagicMock(portfolio=portfolio), db, service, MagicMock())
    cli.onecmd("sell ABC ALL")
    assert "INVALID SELL" in capsys.readouterr().out
    service.get_equity_prices.assert_not_called()
    db.save_portfolio.assert_not_called()


@pytest.mark.parametrize("held, order", [(None, -1), (5, -6), (0.5, -1), (-5, -1)])
def test_short_sales_are_rejected_before_quotes_or_mutation(portfolio, service, held, order):
    if held is not None:
        add_holding(portfolio, held)
    before = deepcopy(portfolio.to_dict())
    db = MagicMock()

    with pytest.raises(ValueError, match="short selling is temporarily disabled"):
        trade_equity(portfolio, "abc", order, db, service)

    assert portfolio.to_dict() == before
    service.get_equity_prices.assert_not_called()
    service.get_equity_year_start_price.assert_not_called()
    db.save_portfolio.assert_not_called()


@pytest.mark.parametrize("held", [None, 5])
def test_cli_rejects_short_sales_without_analyzing(portfolio, service, held, capsys):
    if held is not None:
        add_holding(portfolio, held)
    before = deepcopy(portfolio.to_dict())
    db = MagicMock()
    analyzer = MagicMock(portfolio=portfolio)
    cli = CLI(analyzer, db, service, MagicMock())

    cli.onecmd("sell ABC 6")

    assert "short selling is temporarily disabled" in capsys.readouterr().out
    assert portfolio.to_dict() == before
    service.get_equity_prices.assert_not_called()
    db.save_portfolio.assert_not_called()
    analyzer.analyze.assert_not_called()


@pytest.mark.parametrize("shares, remaining", [(1, -4), (5, 0)])
def test_buying_to_cover_existing_short_remains_allowed(portfolio, service, shares, remaining):
    add_holding(portfolio, shares=-5)
    db = MagicMock()

    trade_equity(portfolio, "ABC", shares, db, service)

    if remaining:
        assert portfolio.equities[0].shares == remaining
    else:
        assert portfolio.equities == []
    assert portfolio.cash == 1000 - 10 * shares
    assert portfolio.trades[0].shares == shares
    db.save_portfolio.assert_called_once_with(portfolio)
