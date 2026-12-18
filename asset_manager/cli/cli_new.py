import argparse
import cmd
import os
from math import isfinite
from typing import IO

from asset_manager.analyze import analyze
from asset_manager.cli.parsers import parse_analyze_arguments, parse_trade_quantity
from asset_manager.cli.portfolio_operations import deposit, trade_equity
from asset_manager.database import Database
from asset_manager.equity_service import EquityService
from asset_manager.objects import Interval
from asset_manager.portfolio_analyzer import PortfolioAnalyzer
from asset_manager.research import research
from asset_manager.treasury_service import TreasuryService
from asset_manager.utilities.excel_utility import ExcelUtility


class CLI(cmd.Cmd):
    prompt = "(asset-manager) "

    def __init__(
        self,
        portfolio_analyzer: PortfolioAnalyzer,
        db: Database,
        equity_service: EquityService,
        treasury_service: TreasuryService,
        completekey: str = "tab",
        stdin: IO[str] | None = None,
        stdout: IO[str] | None = None,
    ) -> None:
        # services
        self.portfolio_analyzer = portfolio_analyzer
        self.db = db
        self.equity_service = equity_service
        self.treasury_service = treasury_service
        self.excel_utility = ExcelUtility(self.portfolio_analyzer)

        # cli config
        super().__init__(completekey, stdin, stdout)

    def do_reweight(self, args: str) -> None:
        """
        Reweights portfolio to optimize mean variance tradeoff and recalculates statistics.

        Usage:
            reweight <time_interval>

        Parameters:
            <time_interval>: Time interval to reweight portfolio. Valid options are 1M, 3M, 6M, 1Y, or 5Y.

        Examples:
            reweight 1Y
        """
        command = args.split()

        if len(command) != 2:
            print('INVALID COMMAND FORMAT - MUST BE "REWEIGHT <TIME_INTERVAL>"')
            print("TIME_INTERVAL = 1M, 3M, 6M, 1Y, or 5Y")
            return

        time_interval = Interval(command[1])

        self.portfolio_analyzer.reweight_to_mvp(time_interval)
        self.portfolio_analyzer.compute_expected_return(time_interval)
        self.portfolio_analyzer.compute_variance(time_interval)

    def do_buy(self, args: str) -> None:
        """
        Buys the specified shares of the given ticker in the command and adds to portfolio.

        Usage:
            buy <ticker> <shares>

        Parameters:
            <ticker>: Ticker of the stock.
            <shares>: Number of shares to purchase.

        Examples:
            buy AAPL 5
        """
        command = args.split()

        if len(command) != 2:
            print('INVALID COMMAND FORMAT - MUST BE "BUY <TICKER> <SHARES>"')
            return

        try:
            ticker = command[0].upper()
            shares = parse_trade_quantity(command[1])
            trade_equity(
                portfolio=self.portfolio_analyzer.portfolio,
                ticker=ticker,
                shares=shares,
                db=self.db,
                equity_service=self.equity_service,
            )
        except ValueError as error:
            print(f"INVALID BUY - {error}")
            return
        except Exception as e:
            print("Exception occurred while trying to buy asset. Please view below")
            print(f"EXCEPTION - {e}")
            return

        try:
            self.portfolio_analyzer.analyze()
        except Exception as error:
            print(f"Trade saved, but portfolio analysis failed: {error}")

    def do_sell(self, args: str) -> None:
        """
        Sells the specified shares of the given ticker in the command and removes from portfolio

        Short selling is temporarily disabled; sell quantities cannot exceed the owned position.

        Usage:
            sell <ticker> <shares>

        Parameters:
            <ticker>: Ticker of the stock.
            <shares>: Number of shares to sell. 'ALL' is accepted and will sell entire position.

        Examples:
            sell AAPL 5
            sell AAPL ALL
        """
        command = args.split()

        if len(command) != 2:
            print('INVALID COMMAND FORMAT - MUST BE "SELL <TICKER> <SHARES>"')
            print('SHARES = numeric value or "ALL"')
            return

        try:
            ticker = command[0].upper()
            shares_str = command[1]
            if shares_str.upper() == "ALL":
                equity = next(
                    (eq for eq in self.portfolio_analyzer.portfolio.equities if eq.ticker == ticker),
                    None,
                )
                if equity is None:
                    raise ValueError("Equity not found in portfolio, but 'ALL' shares was specified")
                # Preserve the exact position quantity when closing a long or short holding.
                shares = equity.shares
            else:
                shares = parse_trade_quantity(shares_str)

            trade_equity(
                portfolio=self.portfolio_analyzer.portfolio,
                ticker=ticker,
                shares=-shares,
                db=self.db,
                equity_service=self.equity_service,
            )
        except ValueError as error:
            print(f"INVALID SELL - {error}")
            return
        except Exception as error:
            print(f"Exception occurred while trying to sell asset: {error}")
            return

        try:
            self.portfolio_analyzer.analyze()
        except Exception as error:
            print(f"Trade saved, but portfolio analysis failed: {error}")

    def do_deposit(self, args: str) -> None:
        """
        Deposits specified cash amount into portfolio.

        Usage:
            deposit <amount>

        Parameters:
            <amount>: Amount of cash to add to portfolio.

        Examples:
            deposit 5000
        """
        command = args.split()

        if len(command) != 1:
            print('INVALID COMMAND FORMAT - MUST BE "DEPOSIT <AMOUNT>"')
            return

        try:
            deposit_amount = float(command[0])
            deposit(
                portfolio=self.portfolio_analyzer.portfolio,
                deposit_amount=deposit_amount,
                db=self.db,
            )
        except ValueError as error:
            print(f"INVALID DEPOSIT - {error}")
        except Exception as error:
            print(f"Unable to deposit: {error}")

    def do_research(self, args: str) -> None:
        """
        Displays annual return, volatility, max drawdown, and a correlation matrix
        using approximately five years of adjusted price history.

        Usage:
            research <ticker> [ticker ...]

        Tickers may be separated by spaces or commas.

        Examples:
            research AAPL
            research AAPL MSFT GOOGL
            research AAPL,MSFT
        """
        tickers = args.replace(",", " ").upper().split()
        if not tickers:
            print('INVALID COMMAND FORMAT - MUST BE "RESEARCH <TICKER> [TICKER ...]"')
            return

        research(tickers, equity_service=self.equity_service)

    def do_analyze(self, args: str) -> None:
        """
        Displays volatility, risk contributions, and historical performance for a theoretical allocation.

        Usage:
            analyze <ticker>:<weight> [ticker:weight ...] [--start_date YYYY-MM-DD] [--end_date YYYY-MM-DD]

        Weights are decimal fractions, so 0.60 represents 60%.
        Weights must be nonnegative and sum to 1. All holdings use the same daily return sample.
        Simulation assumes daily rebalancing without costs.
        Date flags select the price history range, including both endpoints when prices are available.
        End defaults to today; start defaults to the first of the month five years before end.

        Examples:
            analyze SPY:0.60 IEF:0.25 GLD:0.15
            analyze SPY:0.60 IEF:0.25 GLD:0.15 --start_date 2022-01-01 --end_date 2025-12-31
        """
        try:
            arguments = parse_analyze_arguments(args)
        except (ValueError, argparse.ArgumentError) as error:
            print(f"INVALID ANALYZE - {error}")
            return
        except SystemExit:
            # argparse help and usage errors must return to the prompt rather than exit the app.
            return

        # Parse and validate every allocation before passing it to analysis.
        weights: dict[str, float] = {}
        try:
            for allocation in arguments.allocations:
                parts = allocation.split(":")

                # confirm ticker and weight are valid
                if len(parts) != 2 or not parts[0]:
                    raise ValueError(f'expected TICKER:WEIGHT, received "{allocation}"')

                ticker = parts[0].upper()
                weight = float(parts[1])

                # confirm weight is finite and ticker is not duplicated
                if not isfinite(weight):
                    raise ValueError(f"weight for {ticker} must be finite")
                if ticker in weights:
                    raise ValueError(f"duplicate ticker: {ticker}")

                weights[ticker] = weight
        except ValueError as error:
            print(f"INVALID ANALYZE - {error}")
            return

        try:
            analyze(
                weights, equity_service=self.equity_service,
                start_date=arguments.start_date, end_date=arguments.end_date,
            )
        except ValueError as error:
            print(f"UNABLE TO ANALYZE - {error}")

    def do_rates(self, _) -> None:
        """
        Outputs US treasury rates provided by FRED

        Usage:
            rates

        Examples:
            rates
        """

        print("symbol" + "\t\t" + "rate")
        print("US 30 Year" + "\t" + str(self.treasury_service.UST30Y) + "%")
        print("US 10 Year" + "\t" + str(self.treasury_service.UST10Y) + "%")
        print("US 5 Year" + "\t" + str(self.treasury_service.UST5Y) + "%")
        print("US 1 Year" + "\t" + str(self.treasury_service.UST1Y) + "%")
        print("US 6 Month" + "\t" + str(self.treasury_service.UST6MO) + "%")
        print("US 3 Month" + "\t" + str(self.treasury_service.UST3MO) + "%")
        print("US 1 Month" + "\t" + str(self.treasury_service.UST1MO) + "%")
        print("")

    def do_export(self, _) -> None:
        """
        Exports portfolio data into an excel workbook saved in the root project directory.

        Usage:
            export

        Examples:
            export
        """

        self.excel_utility.generate_portfolio_workbook()

    def do_trades(self, command) -> None:
        """
        Outputs ten most recent trades in portfolio.

        Usage:
            trades

        Examples:
            trades
        """

        trades = sorted(
            self.portfolio_analyzer.portfolio.trades,
            key=lambda trade: trade.execution_time,
            reverse=True,
        )
        for i in range(min(len(trades), 10)):
            print(
                f"{'BUY' if trades[i].shares >= 0 else 'SELL'}"
                + "\t"
                + f"{trades[i].ticker}"
                + "\t"
                + f"{abs(trades[i].shares)} SHARES"
                + "\t"
                + f"@ ${trades[i].price}"
                + "\t"
                + f"{trades[i].execution_time}"
            )

        print("")

    def do_exit(self, _) -> bool:
        """
        Exits application.
        """

        return True

    def do_clear(self, _) -> None:
        """
        Clears terminal.
        """

        os.system("cls")
