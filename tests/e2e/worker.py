"""The real workers, with only the address of the AI provider changed: python -m tests.e2e.worker QUEUE... --jobs N

A picture treated just before it is sent also carries the hash of the stored picture it was made from, after the end of
the JPEG, so that the fake provider can tell which one it is."""
import hashlib
import os

import httpx

from app.jobs import queue
from app.workers import images, openrouter, run

address = os.environ["FAKE_AI"]
assert address.startswith("http://127.0.0.1:"), "never the real provider"
openrouter.client = httpx.Client(base_url=address, timeout=30)
look = images.look
images.look = lambda jpeg, name: look(jpeg, name) + b"made from " + hashlib.md5(jpeg).hexdigest().encode()
queue.perform_import_paths()
queue.periodic_registry.periodic_tasks.clear()  # no work by the clock: the tests start it when they need it
run.main()
