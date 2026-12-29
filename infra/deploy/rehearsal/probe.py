"""Synthetic tasks for an internal-only Compose rehearsal, never imported by the app."""

import os
import time

import psycopg
import redis
from app.celery_app import celery_app as app

assert os.environ["APP_ENV"] == "test"
assert os.environ["CELERY_BROKER_URL"] == "redis://cache:6379/0"


def store():
    return redis.Redis(host="cache", db=3, decode_responses=True)


@app.task(name="rehearsal.pulse")
def pulse():
    store().incr("beats")


@app.task(bind=True, name="rehearsal.work", max_retries=1)
def work(self, key, seconds, retry=False):
    r = store()
    r.set(key + ":node", self.request.hostname.split("@")[0])
    r.incr(key + ":started")
    if retry and not self.request.retries:
        raise self.retry(countdown=1)
    with psycopg.connect(
        host="db", dbname="probe", user="probe", connect_timeout=5
    ) as db:
        assert db.execute("select current_database()").fetchone()[0] == "probe"
    time.sleep(seconds)
    r.incr(key + ":finished")


app.conf.beat_schedule = {
    "probe": {
        "task": "rehearsal.pulse",
        "schedule": 5.0,
        "options": {
            "queue": "integration-control",
            "routing_key": "integration-control",
        },
    }
}
