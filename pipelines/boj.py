"""日本銀行 時系列統計データ検索サイトの API から、DB ごとの系列のメタ情報と値を取得する。

API の仕様: https://www.stat-search.boj.or.jp/info/api_manual.pdf
- メタデータ API で DB の全系列 (系列コード・名称・単位・期種・階層) を取る
- コード API に同じ期種の系列コードを 250 件ずつ渡して値を取る。1 回に返る値は
  60,000 件までで、超えた分は NEXTPOSITION から続きを取る
- 高頻度のアクセスは接続を切られることがあるので、リクエストの間を空ける

毎回全系列の値を取り直すと 1,800 リクエスト前後になり、検索サイトに負荷をかける。
そこで値は差分だけを取る。メタデータ (DB ごとに 1 リクエスト) は毎回取り、公開中の
バージョン (FDL_WORKING) の系列の最終更新日と比べて、変わった系列の値だけを取り直す。
変わっていない系列の値は公開中のバージョンから写す。公開中のバージョンに値が 1 行も無い系列は
写せないので、まず前のバージョン (EARLIER_VERSIONS 個まで遡る) に、最終更新日が今と同じ値があれば
そこから写す。どのバージョンにも無い系列は取り直すが、検索サイトに負荷をかけないよう 1 回の実行で BACKFILL_SERIES 件 (既定は 0) までにし、
残りは次の実行に回す。この取り直しは日本時間の 23 時から 6 時までに始まった実行だけが行う。
公開中のバージョンに表が無いときは全系列を取る。
"""

import csv
import datetime
import gzip
import json
import logging
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path

logger = logging.getLogger("pipelines")

BASE = "https://www.stat-search.boj.or.jp/api/v1"
BATCH = 250
INTERVAL_SEC = 1.0
# 公開中のバージョンに値の無い系列を、1 回の実行で取り直す件数の上限 (全 DB の合計)。250 件で 1 リクエスト
# 既定は 0 (取り直さない)。取得元にも値の無い系列は取り直しても値が無いままで、毎回対象になるため。
# 値が欠けたバージョンを公開してしまったときに、環境変数で件数を渡して取り直す
BACKFILL_SERIES = int(os.environ.get("BOJ_BACKFILL_SERIES", "0"))
# 公開中のバージョンに値の無い系列を探しに、遡る前のバージョンの数
EARLIER_VERSIONS = 8
JST = datetime.timezone(datetime.timedelta(hours=9))


def backfill_budget(now: datetime.datetime) -> int:
    """この実行で、値の無い系列を取り直してよい件数。日本時間の 23 時から 6 時までに始まった実行は
    BACKFILL_SERIES、それ以外 (main への push で日中に動く実行、遅れて始まった定期実行) は 0。"""
    hour = now.astimezone(JST).hour
    return BACKFILL_SERIES if hour >= 23 or hour < 6 else 0


# 検索サイトの全 DB。DB 名・DB 名称・統計分野は API マニュアルの「DB 名」の表のとおり
DATABASES = [
    (
        "IR01",
        "基準割引率および基準貸付利率（従来「公定歩合」として掲載されていたもの）の推移",
        "金利（預金・貸出関連）",
    ),
    ("IR02", "預金種類別店頭表示金利の平均年利率等", "金利（預金・貸出関連）"),
    ("IR03", "定期預金の預入期間別平均金利", "金利（預金・貸出関連）"),
    ("IR04", "貸出約定平均金利", "金利（預金・貸出関連）"),
    ("FM01", "無担保コールＯ／Ｎ物レート（毎営業日）", "マーケット関連"),
    ("FM02", "短期金融市場金利", "マーケット関連"),
    ("FM03", "短期金融市場残高", "マーケット関連"),
    ("FM04", "コール市場残高", "マーケット関連"),
    ("FM05", "公社債発行・償還および現存額", "マーケット関連"),
    ("FM06", "公社債消化状況（利付国債）", "マーケット関連"),
    ("FM07", "（参考）国債窓口販売額・窓口販売率（2004年1月まで）", "マーケット関連"),
    ("FM08", "外国為替市況", "マーケット関連"),
    ("FM09", "実効為替レート", "マーケット関連"),
    ("PS01", "各種決済", "決済関連"),
    ("PS02", "フェイルの発生状況", "決済関連"),
    ("MD01", "マネタリーベース", "預金・マネー・貸出"),
    ("MD02", "マネーストック", "預金・マネー・貸出"),
    ("MD03", "マネタリーサーベイ", "預金・マネー・貸出"),
    ("MD04", "（参考）マネーサプライ（M2+CD）増減と信用面の対応", "預金・マネー・貸出"),
    ("MD05", "通貨流通高", "預金・マネー・貸出"),
    ("MD06", "日銀当座預金増減要因と金融調節（実績）", "預金・マネー・貸出"),
    ("MD07", "準備預金額", "預金・マネー・貸出"),
    ("MD08", "業態別の日銀当座預金残高", "預金・マネー・貸出"),
    ("MD09", "マネタリーベースと日本銀行の取引", "預金・マネー・貸出"),
    ("MD10", "預金者別預金", "預金・マネー・貸出"),
    ("MD11", "預金・現金・貸出金", "預金・マネー・貸出"),
    ("MD12", "都道府県別預金・現金・貸出金", "預金・マネー・貸出"),
    ("MD13", "貸出・預金動向", "預金・マネー・貸出"),
    ("MD14", "定期預金の残高および新規受入高", "預金・マネー・貸出"),
    ("LA01", "貸出先別貸出金", "預金・マネー・貸出"),
    ("LA02", "日本銀行貸出", "預金・マネー・貸出"),
    ("LA03", "その他貸出残高", "預金・マネー・貸出"),
    ("LA04", "コミットメントライン契約額、利用額", "預金・マネー・貸出"),
    ("LA05", "主要銀行貸出動向アンケート調査", "預金・マネー・貸出"),
    ("BS01", "日本銀行勘定", "金融機関バランスシート"),
    ("BS02", "民間金融機関の資産・負債", "金融機関バランスシート"),
    ("FF", "資金循環", "資金循環"),
    ("OB01", "日本銀行の対政府取引", "その他の日本銀行関連"),
    ("OB02", "日本銀行が受入れている担保の残高", "その他の日本銀行関連"),
    ("CO", "短観", "短観"),
    ("PR01", "企業物価指数", "物価"),
    ("PR02", "企業向けサービス価格指数", "物価"),
    ("PR03", "製造業部門別投入・産出物価指数", "物価"),
    ("PR04", "＜サテライト指数＞最終需要・中間需要物価指数", "物価"),
    ("PF01", "財政資金収支", "財政関連"),
    ("PF02", "政府債務", "財政関連"),
    ("BP01", "国際収支統計", "国際収支・BIS関連"),
    (
        "BIS",
        "BIS国際資金取引統計および国際与信統計の日本分集計結果",
        "国際収支・BIS関連",
    ),
    ("DER", "デリバティブ取引に関する定例市場報告", "国際収支・BIS関連"),
    ("OT", "その他", "その他"),
]


SERIES_FIELDS = [
    "series_code",
    "name",
    "name_en",
    "unit",
    "unit_en",
    "frequency",
    "category",
    "category_en",
    "layer1",
    "layer2",
    "layer3",
    "layer4",
    "layer5",
    "start_period",
    "end_period",
    "last_update",
    "notes",
    "notes_en",
]
SERIES_KEYS = [
    "SERIES_CODE",
    "NAME_OF_TIME_SERIES_J",
    "NAME_OF_TIME_SERIES",
    "UNIT_J",
    "UNIT",
    "FREQUENCY",
    "CATEGORY_J",
    "CATEGORY",
    "LAYER1",
    "LAYER2",
    "LAYER3",
    "LAYER4",
    "LAYER5",
    "START_OF_THE_TIME_SERIES",
    "END_OF_THE_TIME_SERIES",
    "LAST_UPDATE",
    "NOTES_J",
    "NOTES",
]


requests = 0


def get(api: str, **params) -> dict:
    url = f"{BASE}/{api}?" + urllib.parse.urlencode(
        {"format": "json", "lang": "jp", **params}
    )
    request = urllib.request.Request(
        url, headers={"Accept-Encoding": "gzip", "User-Agent": "queria-dataset-boj"}
    )
    global requests
    for attempt in range(5):
        time.sleep(INTERVAL_SEC * (2**attempt))
        requests += 1
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                body = response.read()
                if response.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
            data = json.loads(body)
        except (OSError, ValueError) as e:
            logger.warning(f"  retry {api} ({e})")
            continue
        if data.get("STATUS") == 200:
            return data
        # 503 はデータベースへのアクセスエラー。少し待てば通る
        if data.get("STATUS") in (500, 503):
            logger.warning(f"  retry {api} ({data.get('MESSAGE')})")
            continue
        raise RuntimeError(
            f"{api} {params}: {data.get('STATUS')} {data.get('MESSAGE')}"
        )
    raise RuntimeError(f"{api} {params}: gave up")


def fetch_series(db: str) -> list[dict]:
    """系列のメタ情報。系列コードの無い行は階層の見出しなので捨てる。

    同じ系列が階層の複数の場所に出てくる (企業向けサービス価格指数の類別など)。
    メタ情報は階層の順に並んでいるので、最初に出てきた場所を残す。
    """
    rows = get("getMetadata", db=db)["RESULTSET"]
    series = {}
    for r in rows:
        if r["SERIES_CODE"] and r["SERIES_CODE"] not in series:
            series[r["SERIES_CODE"]] = dict(
                zip(SERIES_FIELDS, (r.get(k) for k in SERIES_KEYS))
            )
    return list(series.values())


def fetch_values(db: str, codes: list[str]):
    """同じ期種の系列コードの値を (系列コード, 期, 値) で返す。値の無い期 (null) は返さない。"""
    position = 1
    while position:
        data = get("getDataCode", db=db, code=",".join(codes), startPosition=position)
        for r in data["RESULTSET"]:
            values = r.get("VALUES") or {}
            for period, value in zip(
                values.get("SURVEY_DATES", []), values.get("VALUES", [])
            ):
                if value is not None:
                    yield r["SERIES_CODE"], period, value
        position = data.get("NEXTPOSITION")


def authorize(con) -> None:
    """公開中のデータファイルを読むトークンを DuckDB に渡す。非公開のデータセットはトークンが
    無いと 404 になる。トークンは 1 時間で切れるので、読む前に毎回渡し直す (shared/scripts/fdl_read.py)。"""
    from shared.scripts import fdl_read

    for statement in fdl_read.statements():
        con.execute(statement)


def previous_versions():
    """公開中のバージョンを開く。FDL_WORKING が無い (PR のビルド確認) か、表がまだ無いか、
    表の列がこのコードの読む列と違えば None。"""
    working = os.environ.get("FDL_WORKING")
    if not working:
        return None
    import duckdb

    con = duckdb.connect(
        config={"custom_user_agent": os.environ.get("QUERIA_USER_AGENT", "")}
    )
    con.execute("INSTALL ducklake; LOAD ducklake; INSTALL httpfs; LOAD httpfs;")
    authorize(con)
    con.execute(
        f"ATTACH 'ducklake:{working.replace(chr(39), chr(39) * 2)}' AS previous (READ_ONLY, META_TYPE 'sqlite')"
    )
    try:
        con.sql(
            "select s.database, s.last_update_date, o.database from previous.timeseries.series s,"
            " previous.timeseries.observations o limit 1"
        )
    except (duckdb.CatalogException, duckdb.BinderException) as error:
        logger.info(f"  公開中の表が無いか列が違うので全系列を取る: {error}")
        con.close()
        return None
    return con


def earlier_versions(con) -> list[str]:
    """公開中のバージョンより前のバージョンを、新しい順に EARLIER_VERSIONS 個まで con に ATTACH し、
    その名前を返す。保持期間を過ぎたバージョンと、表の列が違うバージョンは飛ばす。
    読めないときは空のリストを返す (値の無い系列は取り直しに回る)。"""
    import duckdb

    remote = os.environ.get("FDL_REMOTE")
    if not con or not remote:
        return []
    names = []
    try:
        from fdl import layout, repo
        from fdl.stores import open_store

        store = open_store(remote)
        root = store.url.rstrip("/") + "/"
        data = repo.data_url(store)
        versions = repo.log(store)
        next(versions, None)  # 公開中のバージョン
        for version in versions:
            if len(names) == EARLIER_VERSIONS:
                break
            if repo.is_expired(store, version.id):
                continue
            name = f"earlier_{len(names)}"
            authorize(con)
            con.execute(
                f"ATTACH 'ducklake:{root}{layout.version_metadata(version)}' AS {name}"
                f" (DATA_PATH '{data}', OVERRIDE_DATA_PATH true, READ_ONLY)"
            )
            try:
                con.sql(
                    f"select s.database, s.last_update_date, o.database from {name}.timeseries.series s,"
                    f" {name}.timeseries.observations o limit 1"
                )
            except (duckdb.CatalogException, duckdb.BinderException):
                con.execute(f"DETACH {name}")
                continue
            names.append(name)
    except Exception as error:  # noqa: BLE001 前のバージョンが読めなくても、取り直しで続ける
        logger.warning(f"  前のバージョンを読めない: {error}")
    logger.info(f"  前のバージョン: {len(names)} 個")
    return names


def restore(
    db: str, out_dir: Path, con, missing: list[dict], earlier: list[str]
) -> tuple[set[str], int]:
    """missing の系列の値を、前のバージョン (新しい順) から out_dir/observations_earlier_<n>.csv.gz に写す。
    写すのは、そのバージョンに値があり、最終更新日が今と同じ系列だけ。返すのは (写した系列コード, 行数)。"""
    wanted = {s["series_code"]: s["last_update"] for s in missing}
    restored: set[str] = set()
    rows = 0
    for n, name in enumerate(earlier):
        if not wanted:
            break
        authorize(con)
        held = dict(
            con.execute(
                f"""select s.series_code, strftime(s.last_update_date, '%Y%m%d')
                from {name}.timeseries.series s
                where s.database = $db and s.series_code in (
                    select series_code from {name}.timeseries.observations where database = $db
                )""",
                {"db": db},
            ).fetchall()
        )
        codes = [code for code, updated in wanted.items() if held.get(code) == updated]
        if not codes:
            continue
        path = out_dir / f"observations_earlier_{n}.csv.gz"
        rows += con.execute(
            f"""copy (
                select series_code, period, value
                from {name}.timeseries.observations
                where database = $db and series_code in (select unnest($codes))
            ) to '{str(path).replace(chr(39), chr(39) * 2)}' (header, compression gzip)""",
            {"db": db, "codes": codes},
        ).fetchone()[0]
        restored.update(codes)
        for code in codes:
            del wanted[code]
    return restored, rows


def to_fetch(series: list[dict], previous: dict[str, str], latest: str) -> list[dict]:
    """値を取り直す系列。新しい系列と最終更新日が変わった系列に加えて、最終更新日が latest
    (前回のバージョンの全 DB で最も新しい最終更新日) 以降の系列も取り直す。最終更新日は日付
    までなので、前回の取得のあとに同じ日のうちにもう一度更新された系列を見落とさないため。
    DB ごとの最新日にすると、四半期の DB では次の公表まで最新の公表分を毎日取り直してしまう"""
    return [
        s
        for s in series
        if previous.get(s["series_code"]) != s["last_update"]
        or (s["last_update"] or "") >= latest
    ]


def previous_latest(con) -> str:
    """前回のバージョンの全 DB で最も新しい最終更新日 (YYYYMMDD)。"""
    authorize(con)
    return (
        con.execute(
            "select strftime(max(last_update_date), '%Y%m%d') from previous.timeseries.series"
        ).fetchone()[0]
        or ""
    )


def download(
    db: str,
    out_dir: Path,
    con,
    latest: str = "",
    backfill: int = 0,
    earlier: list[str] | None = None,
) -> tuple[int, int]:
    """DB の系列と値を out_dir に書く。返すのは (書いた値の行数, 値が無くて取り直した系列の数)。
    backfill は、公開中のバージョンに値の無い系列をこの DB で取り直してよい件数。
    earlier は earlier_versions() が返した前のバージョンの名前。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    # 前のバージョンから写した値のファイル。写す系列が無くても見出しだけのファイルを 1 つ書く
    for old in out_dir.glob("observations_earlier*.csv.gz"):
        old.unlink()
    with gzip.open(out_dir / "observations_earlier.csv.gz", "wt", newline="") as f:
        csv.writer(f).writerow(["series_code", "period", "value"])
    restored: set[str] = set()
    restored_rows = 0
    series = fetch_series(db)
    with open(out_dir / "series.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=SERIES_FIELDS)
        writer.writeheader()
        writer.writerows(series)

    previous = {}
    if con:
        authorize(con)
        previous = dict(
            con.execute(
                "select series_code, strftime(last_update_date, '%Y%m%d') from previous.timeseries.series where database = ?",
                [db],
            ).fetchall()
        )
    fetch = to_fetch(series, previous, latest) if con else series
    if con:
        # 公開中のバージョンに値の無い系列は写せない。値が欠けたままにならないよう、上限までを取り直す
        published = {
            code
            for (code,) in con.execute(
                "select distinct series_code from previous.timeseries.observations where database = ?",
                [db],
            ).fetchall()
        }
        changed = {s["series_code"] for s in fetch}
        missing = [
            s
            for s in series
            if s["series_code"] not in changed and s["series_code"] not in published
        ]
        restored, restored_rows = restore(db, out_dir, con, missing, earlier or [])
        missing = [s for s in missing if s["series_code"] not in restored]
        logger.info(f"  {db}: {len(restored)} series copied from earlier versions")
        refetch = missing[:backfill]
        fetch = fetch + refetch
        logger.info(
            f"  {db}: {len(missing)} series without values, {len(refetch)} to fetch again"
        )
    else:
        refetch = []
    logger.info(f"  {db}: {len(series)} series, {len(fetch)} to fetch")

    by_frequency: dict[str, list[str]] = {}
    for s in fetch:
        by_frequency.setdefault(s["frequency"], []).append(s["series_code"])

    count = 0
    with gzip.open(out_dir / "observations.csv.gz", "wt", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["series_code", "period", "value"])
        for codes in by_frequency.values():
            for i in range(0, len(codes), BATCH):
                for row in fetch_values(db, codes[i : i + BATCH]):
                    writer.writerow(row)
                    count += 1
    logger.info(f"  {db}: {count} values fetched")

    # 取り直さなかった系列の値は公開中のバージョンから写す。写す系列が無くても見出しだけのファイルを書く
    kept = out_dir / "observations_previous.csv.gz"
    fetched = {s["series_code"] for s in fetch}
    keep = [
        s["series_code"]
        for s in series
        if s["series_code"] not in fetched and s["series_code"] not in restored
    ]
    if con and keep:
        authorize(con)
        copied = con.execute(
            f"""copy (
                select series_code, period, value
                from previous.timeseries.observations
                where database = $db and series_code in (select unnest($codes))
            ) to '{str(kept).replace(chr(39), chr(39) * 2)}' (header, compression gzip)""",
            {"db": db, "codes": keep},
        ).fetchone()[0]
        count += copied
        logger.info(f"  {db}: {len(keep)} series kept from the published version")
    else:
        with gzip.open(kept, "wt", newline="") as f:
            csv.writer(f).writerow(["series_code", "period", "value"])
    return count + restored_rows, len(refetch)


def write_counts(out: Path, counts: dict[str, int]) -> None:
    """DB ごとに書いた値の行数。ビルド後の表の行数と比べて、読み込みで行が落ちていないかを確かめる
    (tests/observations_match_written.sql)。"""
    with open(out, "w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["db", "rows"])
        writer.writerows(sorted(counts.items()))


def write_databases(out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["db", "name", "field"])
        writer.writerows(DATABASES)
