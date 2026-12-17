"""Paper-trading runner. Run on an always-on computer (your PC while testing):

    python -m app.trading.runner

It runs one cycle a minute. Stop it with Ctrl+C at any time: everything is stored in the database,
so starting it again carries on safely (no duplicate orders, open positions are picked up again).
"""
import logging
import time
import traceback

from app.db.session import get_db
from app.trading.cycle import run_cycle

log = logging.getLogger("runner")


def main(interval: int = 60):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.info("Paper-trading runner started (cycle every %ss). Ctrl+C to stop.", interval)
    while True:
        started = time.monotonic()
        gen = get_db()
        db = next(gen)
        try:
            out = run_cycle(db)
            a = out["account"]
            log.info("equity %.2f | open %s | %s", a["equity"], a["open_positions"], "; ".join(out["notes"]) or "OK")
        except Exception:
            db.rollback()
            log.error("cycle failed: %s", traceback.format_exc())
        finally:
            db.close()
        time.sleep(max(5, interval - (time.monotonic() - started)))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log.info("Runner stopped.")
