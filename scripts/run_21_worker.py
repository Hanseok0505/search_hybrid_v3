import time, traceback
import os, sys

# allow running as "python scripts/xxx.py" without PYTHONPATH
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.pipeline.queue_store import RedisOutbox
from src.pipeline.apply_event import apply_event
from src.common.config import env

if __name__ == "__main__":
    outbox = RedisOutbox()
    sleep_sec = float(env("WORKER_SLEEP_SEC","0.2"))
    block_ms = int(env("WORKER_BLOCK_MS","1000"))

    consumer = os.getenv("OUTBOX_CONSUMER") or RedisOutbox.default_consumer()

    while True:
        msg = outbox.read_one(consumer=consumer, block_ms=block_ms)
        if not msg:
            time.sleep(sleep_sec)
            continue

        stream_id, ev = msg
        try:
            apply_event(ev)
            outbox.ack(stream_id)
        except Exception as e:
            outbox.retry_or_dead(stream_id, ev, str(e))
            traceback.print_exc()
            time.sleep(min(0.5, sleep_sec))
