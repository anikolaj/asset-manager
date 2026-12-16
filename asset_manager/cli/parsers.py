"""Argument parsing helpers for interactive CLI commands."""

import argparse
import shlex
from datetime import date
from math import isfinite


def parse_date(value: str) -> date:
    """Parse a calendar date written exactly as YYYY-MM-DD."""
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError
        return parsed
    except ValueError as error:
        raise argparse.ArgumentTypeError("dates must be valid calendar dates in YYYY-MM-DD format") from error


def parse_trade_quantity(value: str) -> float:
    """Parse a positive share quantity at the CLI's four-decimal precision."""
    shares = round(float(value), 4)
    if not isfinite(shares) or shares <= 0:
        raise ValueError("share quantity must be positive and finite after rounding to four decimal places")
    return shares


def parse_analyze_arguments(args: str) -> argparse.Namespace:
    """Parse allocations and optional price history dates."""
    parser = argparse.ArgumentParser(prog="analyze", allow_abbrev=False, exit_on_error=False)

    parser.add_argument("allocations", nargs="+", metavar="TICKER:WEIGHT")
    parser.add_argument("--start_date", type=parse_date, metavar="YYYY-MM-DD",
                        help="inclusive start; defaults to the first of the month five years before end")
    parser.add_argument("--end_date", type=parse_date, metavar="YYYY-MM-DD", help="inclusive end; defaults to today")

    return parser.parse_intermixed_args(shlex.split(args))
