"""Simulated external systems: a notice service and a core banking system.

They live in their own SQLite file (`receiver.db`, from RECEIVER_DATABASE_URL). Nothing else
reads that file: the rest of the project uses only the client functions below, exactly as it
would call two outside services.
"""
from loan_system.receiver.client import (ReceiverError, ReceiverTimeout, book_loan, effects, faults,
                             lookup, reset_faults, send_notice, set_faults)

__all__ = ["ReceiverError", "ReceiverTimeout", "book_loan", "effects", "faults", "lookup",
           "reset_faults", "send_notice", "set_faults"]
