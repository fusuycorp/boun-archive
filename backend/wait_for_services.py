import logging
import os
import time
import urllib.parse

import meilisearch
import psycopg2
import redis
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)


def _sanitize_url(raw_url: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(raw_url)
        if parsed.password:
            netloc = f"{parsed.username or ''}:***@{parsed.hostname or ''}"
            if parsed.port:
                netloc += f":{parsed.port}"
            return parsed._replace(netloc=netloc).geturl()
        return raw_url
    except Exception:
        return "[sanitized-url]"


def wait_for_postgres(timeout: int = 120):
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL must be set.")
    print(f"Waiting for PostgreSQL to be ready on: {_sanitize_url(db_url)}...")
    start_time = time.time()
    while True:
        try:
            conn = psycopg2.connect(db_url, connect_timeout=5)
            conn.close()
            print("PostgreSQL is ready!")
            break
        except Exception as e:
            if time.time() - start_time > timeout:
                print("Timeout waiting for PostgreSQL.")
                raise e
            time.sleep(1)


def wait_for_meilisearch(timeout: int = 10, required: bool = False) -> bool:
    meili_url = os.getenv("MEILI_URL", "http://localhost:7700")
    meili_key = os.getenv("MEILI_MASTER_KEY")
    if not meili_key:
        if required:
            raise RuntimeError("MEILI_MASTER_KEY must be set.")
        logger.warning("MEILI_MASTER_KEY is not set; continuing without Meilisearch.")
        return False
    print(f"Waiting for Meilisearch to be ready on: {_sanitize_url(meili_url)}...")
    client = meilisearch.Client(meili_url, meili_key, timeout=5)
    deadline = time.time() + timeout
    last_error: Exception | None = None
    while True:
        try:
            if client.health().get("status") == "available":
                print("Meilisearch is ready!")
                return True
        except Exception as e:
            last_error = e
        if time.time() > deadline:
            if required:
                if last_error is not None:
                    raise last_error
                raise TimeoutError("Timeout waiting for Meilisearch status=available")
            logger.warning(
                "Meilisearch unavailable (%s); continuing with PostgreSQL fallback.",
                last_error or "status!=available",
            )
            return False
        time.sleep(1)


def wait_for_redis(timeout: int = 120):
    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379")
    print(f"Waiting for Redis to be ready on: {_sanitize_url(redis_url)}...")
    client = redis.from_url(redis_url, socket_timeout=5, socket_connect_timeout=5)
    start_time = time.time()
    while True:
        try:
            client.ping()
            print("Redis is ready!")
            return client
        except Exception as e:
            if time.time() - start_time > timeout:
                print("Timeout waiting for Redis.")
                raise e
            time.sleep(1)


if __name__ == "__main__":
    wait_for_postgres()
    wait_for_meilisearch()
    wait_for_redis()
