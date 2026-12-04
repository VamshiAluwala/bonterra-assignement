"""`python -m cbfund.reset`: rebuild schema and load seed data. Separate from server startup (NFR-7)."""
import logging

from cbfund.db import database_url, reset, setup_logging

if __name__ == "__main__":
    setup_logging()
    reset(database_url())
    logging.getLogger("cbfund").info("database reset and seeded")
