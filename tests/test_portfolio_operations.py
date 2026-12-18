from copy import deepcopy
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
from bson import ObjectId
from pymongo.results import UpdateResult

from asset_manager.cli import CLI
from asset_manager.cli.portfolio_operations import deposit, trade_equity
from asset_manager.database.entities import Equity, Lot, Portfolio, Valuation
from asset_manager.database import Database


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


def assert_saved_copy(db, portfolio):
    db.save_portfolio.assert_called_once()
    saved = db.save_portfolio.call_args.args[0]
    assert saved is not portfolio
    assert saved.to_dict() == portfolio.to_dict()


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
    assert_saved_copy(db, portfolio)


@pytest.mark.parametrize("shares, expected_pnl", [(1, 0), (-1, 2)])
def test_valid_trade_updates_existing_holding_and_pnl(portfolio, service, shares, expected_pnl):
    add_holding(portfolio)
    db = MagicMock()
    trade_equity(portfolio, "ABC", shares, db, service)
    assert portfolio.equities[0].shares == 5 + shares
    assert sum(lot.shares for lot in portfolio.equities[0].lots) == 5 + shares
    assert portfolio.cash == 1000 - 10 * shares
    assert portfolio.valuation.realized_pnl == expected_pnl
    assert_saved_copy(db, portfolio)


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
    assert_saved_copy(db, portfolio)
    analyzer.analyze.assert_called_once()


@pytest.mark.parametrize("shares", [1.123456, -1.123456])
def test_sell_all_closes_exact_long_or_short_position(portfolio, service, shares):
    add_holding(portfolio, shares)
    db = MagicMock()
    cli = CLI(MagicMock(portfolio=portfolio), db, service, MagicMock())
    cli.onecmd("sell abc ALL")
    assert portfolio.equities == []
    assert portfolio.trades[0].shares == -shares
    assert_saved_copy(db, portfolio)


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
    assert_saved_copy(db, portfolio)


@pytest.mark.parametrize("held, shares", [(None, 1), (5, 1), (5, -1), (5, -5), (-5, 1)])
def test_trade_save_failure_leaves_live_portfolio_and_nested_references_unchanged(
    portfolio, service, held, shares, capsys,
):
    if held is not None:
        add_holding(portfolio, held)
    before = deepcopy(portfolio.to_dict())
    original_equities, original_trades, original_valuation = portfolio.equities, portfolio.trades, portfolio.valuation
    db = MagicMock()

    def fail_save(candidate):
        assert candidate is not portfolio
        assert candidate.cash == round(before["cash"] - shares * 10, 2)
        assert len(candidate.trades) == 1
        assert portfolio.to_dict() == before
        raise RuntimeError("Database unavailable")

    db.save_portfolio.side_effect = fail_save
    with pytest.raises(RuntimeError, match="Database unavailable"):
        trade_equity(portfolio, "ABC", shares, db, service)

    assert portfolio.to_dict() == before
    assert portfolio.equities is original_equities
    assert portfolio.trades is original_trades
    assert portfolio.valuation is original_valuation
    db.save_portfolio.assert_called_once()
    assert "successfully" not in capsys.readouterr().out


def test_pnl_failure_after_nested_mutations_is_isolated(portfolio, service):
    add_holding(portfolio)
    before = deepcopy(portfolio.to_dict())
    holding, lot = portfolio.equities[0], portfolio.equities[0].lots[0]
    db = MagicMock()

    def fail_pnl(shares, price, equity, candidate):
        assert candidate is not portfolio
        equity.lots[0].shares = 0
        equity.lots.clear()
        candidate.valuation.realized_pnl = 999
        candidate.trades.append(MagicMock())
        raise ValueError("PnL calculation failed")

    with patch("asset_manager.cli.portfolio_operations.pnl.calculate_pnl", side_effect=fail_pnl):
        with pytest.raises(ValueError, match="PnL calculation failed"):
            trade_equity(portfolio, "ABC", -1, db, service)

    assert portfolio.to_dict() == before
    assert portfolio.equities[0] is holding
    assert portfolio.equities[0].lots[0] is lot
    db.save_portfolio.assert_not_called()


def test_successful_trade_publishes_only_after_save_and_keeps_portfolio_identity(portfolio, service):
    add_holding(portfolio)
    before = deepcopy(portfolio.to_dict())
    reference = portfolio
    persisted = []
    db = MagicMock()

    def save(candidate):
        assert portfolio.to_dict() == before
        persisted.append(deepcopy(candidate.to_dict()))

    db.save_portfolio.side_effect = save
    trade_equity(portfolio, "ABC", -1, db, service)

    assert reference is portfolio
    assert reference.to_dict() == persisted[0]
    assert reference.equities[0].shares == 4
    assert reference.valuation.realized_pnl == 2
    db.save_portfolio.assert_called_once()


def test_deposit_save_failure_does_not_change_cash_or_cash_flows(portfolio):
    before = deepcopy(portfolio.to_dict())
    original_flows = portfolio.cash_flows
    db = MagicMock()

    def fail_save(candidate):
        assert portfolio.to_dict() == before
        assert candidate.cash == 1100
        assert candidate.cash_flows[-1].amount == 100
        raise RuntimeError("Database unavailable")

    db.save_portfolio.side_effect = fail_save
    with pytest.raises(RuntimeError, match="Database unavailable"):
        deposit(portfolio, 100, db)
    assert portfolio.to_dict() == before
    assert portfolio.cash_flows is original_flows


def test_deposit_publishes_after_save_and_records_exactly_one_flow(portfolio):
    before = deepcopy(portfolio.to_dict())
    persisted = []
    db = MagicMock()

    def save(candidate):
        assert portfolio.to_dict() == before
        persisted.append(deepcopy(candidate.to_dict()))

    db.save_portfolio.side_effect = save
    deposit(portfolio, 100, db)
    assert portfolio.to_dict() == persisted[0]
    assert portfolio.cash == 1100
    assert len(portfolio.cash_flows) == 1
    db.save_portfolio.assert_called_once()


@pytest.mark.parametrize("acknowledged, matched", [(True, 0), (False, None)])
def test_unconfirmed_database_save_does_not_publish_portfolio(portfolio, service, acknowledged, matched):
    before = deepcopy(portfolio.to_dict())
    db = Database.__new__(Database)
    db.db = MagicMock()
    db.db.get_collection.return_value.update_one.return_value = UpdateResult({"n": matched}, acknowledged)

    with pytest.raises(ValueError, match="not acknowledged|no longer exists"):
        trade_equity(portfolio, "ABC", 1, db, service)
    assert portfolio.to_dict() == before


def test_acknowledged_unchanged_database_document_counts_as_success(portfolio):
    db = Database.__new__(Database)
    db.db = MagicMock()
    db.db.get_collection.return_value.update_one.return_value = UpdateResult({"n": 1, "nModified": 0}, True)
    db.save_portfolio(portfolio)


@pytest.mark.parametrize("operation", ["buy", "sell", "deposit"])
def test_cli_save_failure_does_not_mutate_or_run_analysis(portfolio, service, operation, capsys):
    add_holding(portfolio)
    before = deepcopy(portfolio.to_dict())
    db = MagicMock()
    db.save_portfolio.side_effect = RuntimeError("Database unavailable")
    analyzer = MagicMock(portfolio=portfolio)
    cli = CLI(analyzer, db, service, MagicMock())

    cli.onecmd("deposit 100" if operation == "deposit" else f"{operation} ABC 1")

    assert "Database unavailable" in capsys.readouterr().out
    assert portfolio.to_dict() == before
    analyzer.analyze.assert_not_called()


@pytest.mark.parametrize("operation", ["buy", "sell"])
@pytest.mark.parametrize("error", [ValueError("Analysis failed"), RuntimeError("Analysis failed")])
def test_analysis_failure_reports_trade_as_saved(portfolio, service, operation, error, capsys):
    add_holding(portfolio)
    db = MagicMock()
    analyzer = MagicMock(portfolio=portfolio)
    analyzer.analyze.side_effect = error
    cli = CLI(analyzer, db, service, MagicMock())

    cli.onecmd(f"{operation} ABC 1")

    output = capsys.readouterr().out
    assert "Trade saved, but portfolio analysis failed: Analysis failed" in output
    assert f"INVALID {operation.upper()}" not in output
    assert portfolio.equities[0].shares == (6 if operation == "buy" else 4)
    assert len(portfolio.trades) == 1
    db.save_portfolio.assert_called_once()


@pytest.mark.parametrize("operation", ["buy", "sell", "deposit"])
def test_retry_after_failed_save_records_operation_only_once(portfolio, service, operation):
    add_holding(portfolio)
    before = deepcopy(portfolio.to_dict())
    db = MagicMock()
    db.save_portfolio.side_effect = [RuntimeError("Write rejected"), None]

    def run_operation():
        if operation == "deposit":
            deposit(portfolio, 100, db)
        else:
            trade_equity(portfolio, "ABC", 1 if operation == "buy" else -1, db, service)

    with pytest.raises(RuntimeError, match="Write rejected"):
        run_operation()
    assert portfolio.to_dict() == before

    run_operation()

    if operation == "deposit":
        assert portfolio.cash == 1100
        assert len(portfolio.cash_flows) == 1
        assert portfolio.trades == []
    else:
        assert portfolio.cash == (990 if operation == "buy" else 1010)
        assert portfolio.equities[0].shares == (6 if operation == "buy" else 4)
        assert len(portfolio.trades) == 1
    assert db.save_portfolio.call_count == 2
