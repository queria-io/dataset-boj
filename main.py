"""日本銀行 時系列統計データ検索サイトのデータパイプライン。

1. boj: 検索サイトの全 DB の系列を API で取得し、値は最終更新日が変わった系列だけ取得する
2. dbt: dbt ビルド
"""

import datetime
import logging
from pathlib import Path

from dbt.cli.main import dbtRunner

from pipelines import boj

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("pipelines")


def dbt_build():
    dbt = dbtRunner()
    for command in (["deps"], ["build"], ["docs", "generate"]):
        result = dbt.invoke(command)
        if not result.success:
            raise SystemExit(f"dbt {' '.join(command)} failed")


def fetch():
    boj.write_databases(Path("data/databases.csv"))
    con = boj.previous_versions()
    try:
        latest = boj.previous_latest(con) if con else ""
        backfill = boj.backfill_budget(datetime.datetime.now(datetime.UTC))
        counts = {}
        earlier = boj.earlier_versions(con)
        for db, name, _ in boj.DATABASES:
            logger.info(f"boj: {db} {name}")
            counts[db], refetched = boj.download(
                db, Path("data") / db.lower(), con, latest, backfill, earlier
            )
            backfill -= refetched
        boj.write_counts(Path("data/observation_counts.csv"), counts)
    finally:
        if con:
            con.close()
    logger.info(f"boj: {boj.requests} requests")


def main():
    fetch()
    logger.info("dbt build")
    dbt_build()


if __name__ == "__main__":
    main()
