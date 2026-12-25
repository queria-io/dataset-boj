-- 表の行数は、取得と公開中のバージョンからの写しで書いた行数 (data/observation_counts.csv) と DB ごとに同じ。
-- CSV の読み込みで行が落ちたバージョンを公開しない
with written as (
    select upper(db) as database, cast("rows" as bigint) as written_rows
    from read_csv(
        'data/observation_counts.csv',
        header = true, auto_detect = false, delim = ',', quote = '"', escape = '"',
        columns = {'db': 'VARCHAR', 'rows': 'VARCHAR'}
    )
),

built as (
    select database, count(*) as built_rows
    from {{ ref('observations') }}
    group by database
)

select w.database, w.written_rows, coalesce(b.built_rows, 0) as built_rows
from written as w
left join built as b using (database)
where w.written_rows <> coalesce(b.built_rows, 0)
